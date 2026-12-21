"""Configuration, safe errors and bounded upstream operations. No credentials required."""
import json
import os
import re
import time
from collections import OrderedDict, deque
from concurrent.futures import Future
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from threading import BoundedSemaphore, Lock
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


def setting(name, default, maximum=1_000_000):
    value = int(os.getenv('POSTDROP_' + name, str(default)))
    if not 1 <= value <= maximum:
        raise ValueError(f'POSTDROP_{name} must be between 1 and {maximum}')
    return value


MAX_URL = setting('URL_BYTES', 4096, 12000)
MAX_ITEMS = setting('ITEMS', 4, 4)
MAX_VARIANTS = setting('VARIANTS', 32, 64)
MAX_PROVIDER = setting('JSON_KIB', 1024, 4096) * 1024
MAX_FILE = setting('FILE_MIB', 512, 2047) * 1024**2
MAX_BUNDLE = setting('BUNDLE_MIB', 256, 2047) * 1024**2
MAX_BODY = setting('BODY_KIB', 64, 256) * 1024
MAX_HEADERS = setting('HEADER_KIB', 32, 128) * 1024
TIMEOUT = setting('IO_SECONDS', 15, 90)
LOOKUP_TIMEOUT = setting('LOOKUP_SECONDS', 8, 30)
TRANSFER_TIME = setting('TRANSFER_SECONDS', 600, 3600)
MAX_WORKERS = setting('WORKERS', 32, 256)
CACHE_TIME = setting('CACHE_SECONDS', 60, 300)
CHUNK = 65536
transfers = BoundedSemaphore(setting('TRANSFERS', 6, 64))
lookups = BoundedSemaphore(setting('LOOKUPS', 4, 32))
probes = BoundedSemaphore(setting('PROBES', 8, 64))

ERRORS = {
    'invalid_url': (400, 'Paste a complete X or Twitter post URL or a supported HTTPS media link.'),
    'unsupported': (400, 'This link is unsupported. Use a post link, X photo or direct MP4.'),
    'unavailable': (404, 'The post or file is unavailable. Check the link. It may have been deleted.'),
    'restricted': (403, 'Access is restricted. Only use media you have permission to save.'),
    'no_media': (422, 'This post has no supported photos, animations or MP4 videos.'),
    'provider': (502, 'The post provider could not complete this lookup. Try again later.'),
    'rate_limit': (429, 'Too many requests. Wait before trying again.'),
    'busy': (503, 'MediaRip is busy. Wait for another transfer to finish and retry.'),
    'timeout': (504, 'The request timed out. Check your connection and try again.'),
    'metadata': (502, 'File details are unavailable. Preview or download may still work.'),
    'preview': (502, 'Could not load this preview. Try another quality.'),
    'download': (502, 'Download failed. Try again or choose another quality.'),
    'bundle': (422, 'Could not verify every file. Download the available items individually.'),
    'size': (413, 'Size limit reached. Choose a smaller file or download items individually.'),
    'range': (416, 'Requested video range is unavailable. Reload the preview.'),
    'request': (400, 'Invalid request. Refresh MediaRip and try again.'),
    'missing': (404, 'Unknown endpoint.'),
    'method': (405, 'Unsupported request method.'),
    'internal': (500, 'Something went wrong. Retry in a moment.'),
}


class AppError(Exception):
    def __init__(self, code, *, headers=None):
        self.code = code
        self.status, self.message = ERRORS[code]
        self.headers = headers or {}
        super().__init__(code)


@contextmanager
def slot(pool):
    if not pool.acquire(blocking=False):
        raise AppError('busy', headers={'Retry-After': '2'})
    try:
        yield
    finally:
        pool.release()


class Window:
    """Sliding 60-second windows. No IPs or URLs written to logs."""
    def __init__(self, limit):
        self.limit = limit
        self.lock = Lock()
        self.recent = OrderedDict()

    def take(self, key='global'):
        with self.lock:
            now = time.monotonic()
            while self.recent and next(iter(self.recent.values()))[-1] <= now - 60:
                self.recent.popitem(last=False)
            times = self.recent.setdefault(key, deque())
            while times and times[0] <= now - 60:
                times.popleft()
            if len(times) >= self.limit:
                raise AppError('rate_limit', headers={'Retry-After': str(max(1, int(61 - now + times[0])))})
            times.append(now)
            self.recent.move_to_end(key)


requests = Window(setting('GLOBAL_RPM', 900))
clients = Window(setting('CLIENT_RPM', 180))
providers = Window(setting('PROVIDER_RPM', 60))


class ByteBudget:
    """Count delivered media across the process in rolling one-second buckets."""
    def __init__(self, limit):
        self.limit = limit
        self.lock = Lock()
        self.buckets = deque()
        self.total = 0

    def check(self, amount=0):
        with self.lock:
            now = int(time.monotonic())
            while self.buckets and self.buckets[0][0] <= now - 60:
                self.total -= self.buckets.popleft()[1]
            if self.total + amount > self.limit or self.total >= self.limit:
                raise AppError('rate_limit', headers={'Retry-After': '60'})
            if amount:
                if not self.buckets or self.buckets[-1][0] != now:
                    self.buckets.append([now, 0])
                self.buckets[-1][1] += amount
                self.total += amount


bandwidth = ByteBudget(setting('BANDWIDTH_MIB', 2048) * 1024**2)


class SharedLookups:
    """Share concurrent reads. Retain only explicitly cacheable metadata."""
    def __init__(self):
        self.lock = Lock()
        self.cache = OrderedDict()
        self.pending = {}

    def get(self, key, loader):
        with self.lock:
            cached = self.cache.get(key)
            if cached and time.monotonic() < cached[0]:
                return cached[1]
            future = self.pending.get(key)
            leader = future is None
            if leader:
                future = self.pending[key] = Future()
        if not leader:
            try:
                return future.result(timeout=LOOKUP_TIMEOUT * 2 + 2)
            except TimeoutError:
                raise AppError('timeout') from None
        try:
            data, ttl = loader()
            if ttl > 0:
                with self.lock:
                    self.cache[key] = time.monotonic() + min(CACHE_TIME, ttl), data
                    self.cache.move_to_end(key)
                    while len(self.cache) > 128:
                        self.cache.popitem(last=False)
            future.set_result(data)
            return data
        except Exception as error:
            future.set_exception(error)
            raise
        finally:
            with self.lock:
                self.pending.pop(key, None)


shared = SharedLookups()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def open_url(url, *, method='GET', byte_range=None, timeout=TIMEOUT):
    headers = {'User-Agent': 'MediaRip/1.0', 'Accept-Encoding': 'identity'}
    if byte_range:
        headers['Range'] = byte_range
    request = Request(url, headers=headers, method=method)
    return build_opener(NoRedirect).open(request, timeout=timeout)


_cooldowns = {}
_gate = Lock()


def retry_delay(value):
    if value and re.fullmatch(r'[0-9]{1,10}', value):
        return max(1, int(value))
    try:
        return max(1, int(parsedate_to_datetime(value).timestamp() - time.time()) + 1)
    except (ValueError, TypeError, OverflowError, AttributeError):
        return 60


def upstream(url, failure, *, method='GET', byte_range=None, timeout=TIMEOUT, short=False):
    """Call only with a canonical, allowlisted URL. Never forward client headers."""
    host = urlsplit(url).netloc
    with _gate:
        wait = _cooldowns.get(host, 0) - time.monotonic()
    if wait > 0:
        raise AppError('rate_limit', headers={'Retry-After': str(int(wait) + 1)})
    try:
        return open_url(url, method=method, byte_range=byte_range, timeout=timeout)
    except HTTPError as error:
        with error:
            code = error.code
            if short and code in (301, 302, 303, 307, 308):
                return error.headers.get('Location', '')
            if code in (401, 403, 451):
                raise AppError('restricted') from None
            if code in (404, 410):
                raise AppError('unavailable') from None
            if code == 416:
                span = error.headers.get('Content-Range', '')
                extra = {'Content-Range': span} if re.fullmatch(r'bytes \*/[0-9]{1,18}', span) else {}
                raise AppError('range', headers=extra) from None
            if code == 429 or (code in (502, 503) and 'Retry-After' in error.headers):
                delay = retry_delay(error.headers.get('Retry-After'))
                with _gate:
                    _cooldowns[host] = max(_cooldowns.get(host, 0), time.monotonic() + delay)
                raise AppError('rate_limit', headers={'Retry-After': str(delay)}) from None
            if code in (408, 504):
                raise AppError('timeout') from None
            if code in (502, 503):
                raise AppError(failure) from error
            raise AppError(failure) from None
    except (OSError, HTTPException) as error:
        if isinstance(getattr(error, 'reason', error), TimeoutError):
            raise AppError('timeout') from error
        raise AppError(failure) from None


def expand_short(url):
    if not re.fullmatch(r'https://t\.co/[A-Za-z0-9]{1,64}/?', url):
        raise AppError('invalid_url')
    with slot(lookups):
        providers.take()
        target = upstream(url, 'unsupported', method='HEAD', short=True, timeout=LOOKUP_TIMEOUT)
        if isinstance(target, str):
            return target
        target.close()
        raise AppError('unsupported')


def read_json(response):
    length = response.headers.get('Content-Length')
    if length and (not re.fullmatch('[0-9]{1,12}', length) or int(length) > MAX_PROVIDER):
        raise AppError('provider')
    deadline = time.monotonic() + LOOKUP_TIMEOUT
    raw = bytearray()
    while len(raw) <= MAX_PROVIDER:
        if time.monotonic() >= deadline:
            raise AppError('timeout')
        chunk = response.read1(min(CHUNK, MAX_PROVIDER + 1 - len(raw)))
        if not chunk:
            break
        raw.extend(chunk)
    if len(raw) > MAX_PROVIDER or (length and int(length) != len(raw)):
        raise AppError('provider')
    try:
        result = json.loads(raw)
    except (ValueError, RecursionError):
        raise AppError('provider') from None
    if not isinstance(result, dict):
        raise AppError('provider')
    return result


def provider_json(url):
    if not re.fullmatch(r'https://api\.fxtwitter\.com/i/status/[0-9]{1,22}', url):
        raise AppError('invalid_url')

    def load():
        with slot(lookups):
            for attempt in range(2):
                providers.take()
                try:
                    with upstream(url, 'provider', timeout=LOOKUP_TIMEOUT) as response:
                        return read_json(response), 0
                except AppError as error:
                    if attempt or getattr(error.__cause__, 'code', None) not in (502, 503):
                        raise
                    time.sleep(.35)
                except TimeoutError:
                    raise AppError('timeout') from None
                except (HTTPException, OSError):
                    raise AppError('provider') from None
    return shared.get(url, load)
