"""Invitation-only sample release. Never start server.py on a beta host."""
import hashlib
import hmac
import logging
import os
import re
import secrets
import ssl
import socket
import threading
import time
from http.cookies import SimpleCookie
from urllib.parse import urlsplit

# Set before core is imported by the standalone release process.
if __name__ == '__main__':
    for name, default in dict(WORKERS=12, TRANSFERS=2, FILE_MIB=24, BUNDLE_MIB=32,
                              BANDWIDTH_MIB=48, IO_SECONDS=8, TRANSFER_SECONDS=90,
                              GLOBAL_RPM=180, LOOKUPS=1, PROBES=2, PROVIDER_RPM=6).items():
        os.environ.setdefault('POSTDROP_' + name, str(default))

import core
import samples
from server import Handler, Server, ROOT, fields

COOKIE = '__Host-mr'
PUBLIC = ('/styles.css', '/mark.svg', '/favicon.svg')
core.ERRORS.update({
    'login': (401, 'Your invitation session has expired. Reload and sign in.'),
    'quota': (429, 'The beta media allowance is used up. Try again tomorrow UTC.'),
    'samples': (403, 'Live links are disabled. Use the generated sample set.'),
})


class Gate:
    def __init__(self, origin, hashes):
        if not re.fullmatch(r'https://[a-z0-9.-]+(?::[0-9]{1,5})?', origin):
            raise ValueError('Expected an HTTPS origin')
        self.origin = origin
        self.invites = [] if hashes is None else hashes.split(',')
        if (hashes is not None and not 1 <= len(self.invites) <= 32) or not all(
                re.fullmatch('[0-9a-f]{64}', v) for v in self.invites):
            raise ValueError('Set MR_INVITES to the generated SHA-256 verifiers')
        self.sessions = {}
        self.lock = threading.Lock()
        self.attempts = core.Window(core.setting('LOGIN_RPM', 10, 60))
        self.rate = core.Window(core.setting('SESSION_RPM', 60, 300))
        self.capacity = core.setting('SESSIONS', 8, 32)
        self.ttl = core.setting('SESSION_MINUTES', 240, 720) * 60
        self.limit = core.setting('DAILY_MIB', 96, 4096) * 1024**2
        self.day = self.used = 0

    def reserve(self, length, minute=None):
        with self.lock:
            day = int(time.time() // 86400)
            if day > self.day:
                self.day, self.used = day, 0
            if self.used + length > self.limit:
                raise core.AppError('quota')
            if minute is not None:
                minute.check(length)
            self.used += length
            logging.info('beta media reserved today: %d / %d bytes', self.used, self.limit)

    def access(self, token='', password=None, revoke=False):
        with self.lock:
            now = time.monotonic()
            self.sessions = {k: v for k, v in self.sessions.items() if v[1] > now}
            if revoke:
                self.sessions.pop(token, None)
                return None
            if password is None:
                return self.sessions.get(token, (None,))[0]
            digest = hashlib.sha256(password.encode()).hexdigest()
            if not re.fullmatch(r'[A-Za-z0-9_-]{43}', password) or not any(
                    hmac.compare_digest(digest, v) for v in self.invites):
                return None
            # Re-login with one invitation invalidates its previous browser.
            self.sessions = {k: v for k, v in self.sessions.items() if v[0] != digest}
            if len(self.sessions) >= self.capacity:
                raise core.AppError('busy')
            token = secrets.token_urlsafe(32)
            self.sessions[token] = (digest, now + self.ttl)
            return token


class Beta(Handler):
    def setup(self):
        # Negotiate TLS inside the bounded worker, never on the accept loop.
        self.request.settimeout(core.TIMEOUT)
        self.request = self.server.context.wrap_socket(self.request, server_side=True)
        super().setup()

    def finish(self):
        try:
            super().finish()
        finally:
            try:
                self.connection.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            self.connection.close()

    def send_header(self, keyword, value):
        if keyword == 'Referrer-Policy':
            value = 'same-origin'  # preserve Origin for same-origin form POSTs
        if keyword == 'Content-Security-Policy':
            value = value.replace(' https://pbs.twimg.com', '')
            if self.path in ('/', '/login', '/admin'):
                value = value.replace("frame-ancestors 'self'", "frame-ancestors 'none'")
        super().send_header(keyword, value)

    def begin(self, status, kind, length, extra=None):
        headers = {'X-Robots-Tag': 'noindex, nofollow, noarchive',
                   'Strict-Transport-Security': 'max-age=86400'}
        super().begin(status, kind, length, {**headers, **(extra or {})})

    def page(self, name, status=200, error=''):
        html = (ROOT / name).read_text()
        if name == 'index.html':
            html = html.replace('<!-- beta -->', (ROOT / 'panel.html').read_text())
            start = html.index('<p>No sign-in required.')
            end = html.index('</p>', start)
            html = html[:start] + '<p>Sample links require an active invitation session. Use Feedback to prepare a report for the host.' + html[end:]
            html = html.replace('Save photos, videos and GIFs from public X (Twitter) posts.',
                                'Generated samples only. Live X links are disabled.')
            html = html.replace('Paste a public X or Twitter post link, or a direct Twitter media link.',
                                'Select Load samples. This beta never contacts X or FxTwitter.')
            html = html.replace('Paste an X or Twitter link…', 'Sample set').replace(
                'inputmode="url"', 'value="samples"').replace('id="lookup"', 'id="lookup" data-samples')
            html = html.replace('Get media', 'Load samples').replace('id="clear" aria-label="Clear link and results" title="Clear link and results" hidden', 'id="clear" aria-label="Clear link and results" title="Clear link and results"')
        body = html.replace('<!-- error -->', error).encode()
        self.begin(status, 'text/html; charset=utf-8', len(body))
        self.wfile.write(body)

    def redirect(self, token=''):
        age = self.server.gate.ttl if token else 0
        target = '/admin' if token and getattr(self, 'owner_login', False) else '/'
        self.begin(303, 'text/plain', 0, {'Location': target,
                   'Set-Cookie': f'{COOKIE}={token}; Path=/; Secure; HttpOnly; SameSite=Strict; Max-Age={age}'})

    def trusted_transport(self):
        return isinstance(self.connection, ssl.SSLSocket)

    def dispatch(self):
        gate = self.server.gate
        if (self.headers.get_all('Host') != [gate.origin[8:]]
                or not self.trusted_transport()
                or 'Transfer-Encoding' in self.headers or len(self.path) > 1024
                or sum(len(k)+len(v)+4 for k,v in self.headers.items()) > core.MAX_HEADERS):
            raise core.AppError('request')
        req = urlsplit(self.path)
        if req.scheme or req.netloc or req.fragment:
            raise core.AppError('request')
        if self.command == 'POST' and self.headers.get_all('Origin') != [gate.origin]:
            raise core.AppError('restricted')
        if self.command == 'GET' and self.path in PUBLIC:
            return super().dispatch()
        cookies = SimpleCookie()
        cookies.load(self.headers.get('Cookie', ''))
        token = cookies[COOKIE].value if COOKIE in cookies else ''
        if self.command == 'POST' and self.path == '/logout':
            gate.access(token, revoke=True)
            return self.redirect()
        if self.command == 'POST' and self.path == '/login':
            length = self.headers.get('Content-Length', '')
            if (self.headers.get_content_type() != 'application/x-www-form-urlencoded'
                    or len(self.headers.get_all('Content-Length', [])) != 1
                    or not re.fullmatch('[0-9]{1,4}', length) or int(length)>2048):
                raise core.AppError('request')
            try:
                password = fields(self.rfile.read(int(length)).decode()).get('password', '')
            except UnicodeError:
                raise core.AppError('request') from None
            try:
                gate.attempts.take()
            except core.AppError:
                return self.page('login.html', 429, 'Too many attempts. Wait one minute and retry.')
            try:
                new = gate.access(password=password)
                if new and hasattr(gate, 'directory'):
                    self.owner_login = gate.directory.is_owner(password)
            except core.AppError as error:
                if error.code == 'directory':
                    return self.page('login.html', 503, error.message)
                return self.page('login.html', 503, 'All tester slots are busy. Please try later.')
            if not new:
                return self.page('login.html', 401, 'Invalid invitation password. Please try again.')
            return self.redirect(new)
        identity = gate.access(token)
        if not identity:
            if self.path in ('/', '/admin') and self.command == 'GET':
                return self.page('login.html')
            raise core.AppError('login')
        if self.headers.get('Sec-Fetch-Site') in ('same-site', 'cross-site'):
            raise core.AppError('restricted')
        self.is_owner = identity == 'owner' and hasattr(gate, 'directory')
        if req.path.startswith('/admin'):
            if not self.is_owner:
                raise core.AppError('owner' if hasattr(gate, 'directory') else 'restricted')
            return self.administration(req, token)
        if self.command == 'GET' and self.path == '/':
            return self.page('index.html')
        if self.command == 'GET' and self.path == '/app.js':
            return super().dispatch()
        core.requests.take()
        gate.rate.take(identity)
        return self.serve_media(req, token)

    def serve_media(self, req, token):
        return samples.serve(self, req, fields(req.query), self.server.gate)


def local_server(port, cert, key, hashes):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    server = Server(('127.0.0.1', port), Beta)
    server.context = context
    try:
        server.gate = Gate(f'https://127.0.0.1:{server.server_port}', hashes)
        return server
    except Exception:
        server.server_close()
        raise


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    with local_server(int(os.getenv('PORT', '3443')), os.environ['MR_CERT'],
                      os.environ['MR_KEY'], os.environ['MR_INVITES']) as httpd:
        httpd.serve_forever()
