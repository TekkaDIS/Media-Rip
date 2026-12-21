"""Validate upstream media and stream exact bytes to browser or a store-only ZIP."""
import re
import time
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from urllib.parse import urlsplit

import core
from core import AppError
from x_adapter import media, media_type


TYPES = {
    'video/mp4': 'mp4', 'image/jpeg': 'jpg', 'image/png': 'png',
    'image/webp': 'webp', 'image/gif': 'gif',
}


@dataclass(frozen=True)
class File:
    url: str
    post: str = ''
    index: int = 1

    @classmethod
    def parse(cls, item):
        if not isinstance(item, dict):
            raise AppError('request')
        post = item.get('post')
        if post is None:
            post = ''
        number = item.get('index', 1)
        if (not isinstance(post, str) or not re.fullmatch(r'[0-9]{0,22}', post)
                or type(number) not in (str, int) or not re.fullmatch('[1-4]', str(number))):
            raise AppError('request')
        return cls(media(item.get('url')), post, int(number))

    def filename(self, mime):
        path = urlsplit(self.url).path
        name = f'x-{self.post}-{self.index:02d}' if self.post else PurePosixPath(path).stem
        name = re.sub(r'[^A-Za-z0-9_-]', '', name)[:72] or 'media'
        pixels = re.search(r'/vid/(?:avc1/)?([1-9][0-9]{0,4}x[1-9][0-9]{0,4})/', path)
        if pixels and mime == 'video/mp4':
            name += '-' + pixels[1]
        return f'mediarip-{name}.{TYPES[mime]}'


def length_of(headers):
    values = headers.get_all('Content-Length', [])
    if not values:
        return None
    if len(values) != 1 or 'Transfer-Encoding' in headers or not re.fullmatch('[0-9]{1,16}', values[0]):
        return None
    value = int(values[0])
    return value if 0 < value < 2**53 else None


def check_type(response, url, failure):
    headers = response.headers
    mime = headers.get_content_type()
    if (len(headers.get_all('Content-Type', [])) != 1 or mime not in TYPES
            or (media_type(url) == 'video') != (mime == 'video/mp4')
            or headers.get('Content-Encoding', 'identity').lower() != 'identity'):
        raise AppError(failure)
    return mime


def inspect_file(url, *, fresh=False):
    url = media(url)

    def load():
        with core.slot(core.probes), core.upstream(
                url, 'metadata', method='HEAD', timeout=core.LOOKUP_TIMEOUT) as response:
            headers = response.headers
            if response.status != 200 or 'Content-Range' in headers:
                raise AppError('metadata')
            mime = check_type(response, url, 'metadata')
            controls = ','.join(headers.get_all('Cache-Control', [])).lower()
            match = re.search(r'(?:^|,)\s*max-age=([0-9]{1,10})(?:\s*,|$)', controls)
            age = headers.get('Age', '0')
            ttl = 0
            if (match and re.fullmatch('[0-9]{1,10}', age) and 'public' in controls
                    and not any(v in controls for v in ('no-cache', 'no-store', 'private'))
                    and 'Set-Cookie' not in headers and '*' not in headers.get('Vary', '')):
                ttl = max(0, int(match[1]) - int(age))
            return (mime, length_of(headers)), ttl
    # ZIP preparation needs a fresh plan even when the UI queried sizes earlier.
    return load()[0] if fresh else core.shared.get(url, load)


def check_range(value):
    if not value:
        return
    request = re.fullmatch(r'bytes=([0-9]{0,16})-([0-9]{0,16})', value)
    if (not request or (not request[1] and not int(request[2] or 0))
            or (request[1] and request[2] and int(request[1]) > int(request[2]))):
        raise AppError('range')


def validate_response(response, file, requested, failure):
    headers = response.headers
    mime = check_type(response, file.url, failure)
    length = length_of(headers)
    if length is None and 'Content-Length' in headers:
        raise AppError(failure)
    if response.status == 206 and requested:
        span = re.fullmatch(r'bytes ([0-9]{1,16})-([0-9]{1,16})/([0-9]{1,16})',
                            headers.get('Content-Range', ''))
        if not span or len(headers.get_all('Content-Range')) != 1:
            raise AppError(failure)
        start, end, total = map(int, span.groups())
        left, right = requested[6:].split('-')
        first = int(left) if left else max(0, total - int(right))
        last = min(total - 1, int(right)) if left and right else total - 1
        if (not start <= end < total or first != start or end > last
                or length is not None and length != end - start + 1):
            raise AppError(failure)
        if total > core.MAX_FILE:
            raise AppError('size')
        length = end - start + 1
    elif response.status != 200 or 'Content-Range' in headers:
        raise AppError(failure)
    if length and length > core.MAX_FILE:
        raise AppError('size')
    return mime, length


def remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise AppError('timeout')
    return min(core.TIMEOUT, seconds)


def chunks(response, length, deadline, *, reserved=False):
    sent = 0
    while length is None or sent < length:
        remaining(deadline)
        limit = core.MAX_FILE + 1 if length is None else length
        block = response.read1(min(core.CHUNK, limit - sent))
        if not block:
            if length is not None or not sent:
                raise AppError('download')
            return
        sent += len(block)
        if sent > core.MAX_FILE:
            raise AppError('size')
        remaining(deadline)
        if not reserved:
            core.bandwidth.check(len(block))
        yield block


def deliver(handler, file, mode):
    core.bandwidth.check()
    kind = media_type(file.url)
    if mode in ('stream', 'image') and kind != ('video' if mode == 'stream' else 'image'):
        raise AppError('unsupported')
    requested = None
    if mode == 'stream':
        if len(handler.headers.get_all('Range', [])) > 1:
            raise AppError('range')
        requested = handler.headers.get('Range')
        check_range(requested)
    failure = 'download' if mode == 'download' else 'preview'
    deadline = time.monotonic() + core.TRANSFER_TIME
    with core.slot(core.transfers), core.upstream(
            file.url, failure, byte_range=requested, timeout=remaining(deadline)) as response:
        mime, length = validate_response(response, file, requested, failure)
        disposition = 'inline'
        if mode == 'download':
            disposition = f'attachment; filename="{file.filename(mime)}"'
        headers = {'Content-Disposition': disposition}
        if response.status == 206:
            headers['Content-Range'] = response.headers['Content-Range']
        if mode == 'stream' and (response.status == 206 or response.headers.get('Accept-Ranges') == 'bytes'):
            headers['Accept-Ranges'] = 'bytes'
        handler.begin(response.status, mime, length, headers)
        for block in chunks(response, length, deadline, reserved=getattr(handler, 'media_reserved', False)):
            if length is None:
                handler.wfile.write(b'%X\r\n' % len(block) + block + b'\r\n')
            else:
                handler.wfile.write(block)
        if length is None:
            handler.wfile.write(b'0\r\n\r\n')


class ZipSink:
    """Non-seekable writer. Suppress ZIP trailers on interruption so the browser detects truncation."""
    def __init__(self, dest):
        self.dest = dest
        self.failed = False

    def write(self, data):
        if not self.failed:
            self.dest.write(data)
        return len(data)

    def flush(self):
        self.dest.flush()


def bundle(handler, items):
    if not isinstance(items, list) or not 2 <= len(items) <= core.MAX_ITEMS:
        raise AppError('bundle')
    core.bandwidth.check()
    files = [File.parse(item) for item in items]
    if (not files[0].post or any(f.post != files[0].post for f in files)
            or len({f.index for f in files}) != len(files)):
        raise AppError('bundle')
    deadline = time.monotonic() + core.TRANSFER_TIME
    with core.slot(core.transfers):
        plan = []
        total = 0
        for file in files:
            remaining(deadline)
            mime, size = inspect_file(file.url, fresh=True)
            if size is None:
                raise AppError('bundle')
            total += size
            if total > core.MAX_BUNDLE or size > core.MAX_FILE:
                raise AppError('size')
            plan.append((file, file.filename(mime), mime, size))

        # Classic ZIP_STORED, ASCII names, no extras. Local record (30),
        # data descriptor (16), central entry (46), two names and EOCD (22).
        length = 22 + total + sum(92 + 2 * len(name) for _, name, _, _ in plan)
        sink = ZipSink(handler.wfile)
        with zipfile.ZipFile(sink, 'w', compression=zipfile.ZIP_STORED, allowZip64=False) as archive:
            try:
                for i, (file, name, mime, size) in enumerate(plan):
                    with core.upstream(file.url, 'download', timeout=remaining(deadline)) as response:
                        if validate_response(response, file, None, 'download') != (mime, size):
                            raise AppError('bundle')
                        if i == 0:
                            handler.begin(200, 'application/zip', length, {
                                'Content-Disposition': f'attachment; filename="mediarip-x-{file.post}.zip"'})
                        with archive.open(name, 'w') as entry:
                            for block in chunks(response, size, deadline, reserved=getattr(handler, 'media_reserved', False)):
                                entry.write(block)
            except Exception:
                sink.failed = True
                raise
