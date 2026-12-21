"""MediaRip HTTP boundary. Only the explicit asset and API routes are served."""
import json
import logging
import os
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import BoundedSemaphore
from urllib.parse import parse_qs, urlsplit

import core
import delivery
import x_adapter
from core import AppError

ROOT = Path(__file__).resolve().parent
STATIC = {'/mark.svg': ('mark.svg', 'image/svg+xml'),
          '/favicon.svg': ('favicon.svg', 'image/svg+xml'),
          '/': ('index.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'),
          '/styles.css': ('styles.css', 'text/css')}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
       "img-src 'self' https://pbs.twimg.com data:; media-src 'self'; frame-src 'self'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'self'; object-src 'none'")


def fields(raw):
    try:
        pairs = parse_qs(raw, keep_blank_values=True, max_num_fields=8, errors='strict')
    except ValueError:
        raise AppError('request') from None
    if any(len(values) > 1 for values in pairs.values()):
        raise AppError('request')
    return {key: value[0] for key, value in pairs.items()}


class Server(ThreadingHTTPServer):
    request_queue_size = 32

    def __init__(self, *args, **kwargs):
        self.workers = BoundedSemaphore(core.MAX_WORKERS)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self.workers.acquire(blocking=False):
            try:
                request.settimeout(1)
                request.sendall(b'HTTP/1.1 503 Busy\r\nRetry-After: 2\r\nConnection: close\r\n'
                                b'Content-Length: 0\r\n\r\n')
            finally:
                self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.workers.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.workers.release()

    def handle_error(self, request, client_address):
        logging.warning('connection closed unexpectedly')


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    timeout = core.TIMEOUT
    server_version = 'MediaRip'
    sys_version = ''
    started = False

    def log_message(self, *args):
        # The request target contains submitted links. Never print it.
        pass

    def begin(self, status, kind, length, extra=None):
        self.started = True
        self.close_connection = True
        self.send_response(status)
        self.send_header('Connection', 'close')
        self.send_header('Content-Type', kind)
        if length is not None:
            self.send_header('Content-Length', str(length))
        else:
            self.send_header('Transfer-Encoding', 'chunked')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('Permissions-Policy', 'camera=(), microphone=(), geolocation=(), fullscreen=(self)')
        self.send_header('Content-Security-Policy', CSP)
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()

    def reply(self, obj, status=200, headers=None):
        body = json.dumps(obj, allow_nan=False).encode()
        self.begin(status, 'application/json', len(body), headers)
        if self.command != 'HEAD':
            self.wfile.write(body)

    def problem(self, error):
        if self.started:
            # No trailing HTML/JSON can safely be appended to an unfinished file.
            self.close_connection = True
            logging.warning('transfer stopped (%s)', error.code)
            return
        if error.status >= 500:
            logging.warning('upstream or server failure (%s)', error.code)
        self.reply({'error': {'code': error.code, 'message': error.message}},
                   error.status, error.headers)

    def send_error(self, code, *args, **kwargs):
        self.problem(AppError('method' if code == 501 else 'request'))

    def read_bundle(self):
        if (self.headers.get_content_type() != 'application/x-www-form-urlencoded'
                or len(self.headers.get_all('Content-Length', [])) != 1):
            raise AppError('request')
        length = self.headers['Content-Length']
        if not length.isascii() or not length.isdigit() or len(length) > 9:
            raise AppError('request')
        length = int(length)
        if length > core.MAX_BODY:
            raise AppError('size')
        body = self.rfile.read(length)
        if len(body) != length:
            raise AppError('request')
        try:
            return json.loads(fields(body.decode('utf8')).get('items', ''))
        except (ValueError, RecursionError):
            raise AppError('request') from None

    def dispatch(self):
        if (len(self.path) > core.MAX_URL * 3 + 256
                or sum(len(k) + len(v) + 4 for k, v in self.headers.items()) > core.MAX_HEADERS):
            raise AppError('size')
        if 'Transfer-Encoding' in self.headers:
            raise AppError('request')
        try:
            req = urlsplit(self.path)
        except ValueError:
            raise AppError('request') from None
        if req.scheme or req.netloc:
            raise AppError('request')
        if self.command == 'GET' and req.path in STATIC:
            filename, kind = STATIC[req.path]
            data = (ROOT / filename).read_bytes()
            self.begin(200, kind + '; charset=utf-8', len(data))
            return self.wfile.write(data)

        if req.path not in ('/resolve', '/stream', '/metadata', '/download', '/bundle', '/image'):
            raise AppError('missing')
        if self.headers.get('Sec-Fetch-Site') in ('same-site', 'cross-site'):
            raise AppError('restricted')
        core.requests.take()
        core.clients.take(self.client_address[0])
        if req.path == '/bundle':
            if self.command != 'POST':
                raise AppError('method')
            return delivery.bundle(self, self.read_bundle())
        if self.command != 'GET':
            raise AppError('method')
        query = fields(req.query)
        url = query.get('url', '').strip()
        if req.path == '/resolve':
            results = x_adapter.resolve(url)
            return self.reply(results if query.get('details') == '1' else [m['url'] for m in results])
        if req.path == '/metadata':
            mime, size = delivery.inspect_file(url)
            return self.reply({'format': mime.split('/')[1].upper(), 'bytes': size})
        file = delivery.File.parse(query)
        delivery.deliver(self, file, req.path[1:])

    def do_GET(self):
        try:
            self.dispatch()
        except AppError as error:
            self.problem(error)
        except TimeoutError:
            self.problem(AppError('timeout'))
        except (ConnectionResetError, BrokenPipeError):
            self.close_connection = True
        except (HTTPException, OSError):
            self.problem(AppError('download' if self.started else 'provider'))
        except Exception:
            self.problem(AppError('internal'))

    do_POST = do_GET


if __name__ == '__main__':
    with Server((os.getenv('POSTDROP_HOST', '0.0.0.0'), core.setting('PORT', 3000, 65535)), Handler) as server:
        server.serve_forever()
