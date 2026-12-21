"""Hosted entry point. Render terminates public TLS. No direct URL relay."""
import logging
import os
import re
import secrets
import time
from collections import OrderedDict

if __name__ == '__main__':
    for key, value in dict(WORKERS=12, TRANSFERS=2, FILE_MIB=24, BUNDLE_MIB=32,
                           BANDWIDTH_MIB=48, IO_SECONDS=8, TRANSFER_SECONDS=90,
                           GLOBAL_RPM=180, LOOKUPS=1, PROBES=2, PROVIDER_RPM=8).items():
        os.environ.setdefault('POSTDROP_' + key, str(value))

import beta
import core
import delivery
import server
import x_adapter

core.ERRORS.update({
    'approval': (403, 'Use a permitted X post from your host’s invitation. Direct media links are disabled.'),
    'expired': (403, 'This media selection expired. Submit the post again.'),
    'unknown_size': (413, 'Unable to verify the file size. Choose another quality.'),
})


class FriendsGate(beta.Gate):
    def __init__(self, origin, hashes, ids):
        super().__init__(origin, hashes)
        self.posts = frozenset(ids.split(',')) if ids else frozenset()
        if len(self.posts) > 50 or any(not re.fullmatch('[0-9]{1,22}', i) for i in self.posts):
            raise ValueError('MR_POST_IDS requires comma-separated numeric post IDs')
        self.grants = OrderedDict()

    def select(self, token, link):
        parts = x_adapter._parse(link)
        if parts.netloc == 't.co' or parts.netloc.endswith('twimg.com'):
            raise core.AppError('approval')
        post = x_adapter._post_id(parts)
        if post not in self.posts:
            raise core.AppError('approval')
        results = x_adapter.resolve('https://x.com/i/status/' + post)
        with self.lock:
            self.expire()
            for item in results:
                for variant in item['variants']:
                    ref = secrets.token_hex(16)
                    variant['ref'] = ref
                    file = delivery.File.parse(dict(url=variant['url'], post=post, index=item['index']))
                    self.grants[ref] = (time.monotonic()+900, token, file)
            while len(self.grants) > 2048:
                self.grants.popitem(last=False)
        return results

    def expire(self):
        while self.grants and next(iter(self.grants.values()))[0] <= time.monotonic():
            self.grants.popitem(last=False)

    def file(self, token, ref):
        with self.lock:
            self.expire()
            if not isinstance(ref, str) or ref not in self.grants or self.grants[ref][1] != token:
                raise core.AppError('expired')
            return self.grants[ref][2]


class ManagedGate(FriendsGate):
    def __init__(self, origin, directory, ids):
        super().__init__(origin, None, ids)
        self.directory = directory

    def access(self, token='', password=None, revoke=False):
        if password is not None:
            return self.directory.login(password, self.ttl, self.capacity)
        return self.directory.session(token, revoke)


class Friends(beta.Beta):
    def administration(self, req, token):
        from accounts import respond
        return respond(self, req, token)

    def page(self, name, status=200, error=''):
        if name != 'index.html':
            return super().page(name, status, error)
        html = (server.ROOT / name).read_text()
        panel = (server.ROOT / 'panel.html').read_text()
        if self.is_owner:
            panel = panel.replace('<b>Private beta</b>', '<a href="/admin" id="owner-link">Owner panel</a>')
        html = html.replace('<!-- beta -->', panel)
        html = html.replace('id="lookup"', 'id="lookup" data-friends')
        html = html.replace('Save photos, videos and GIFs from public X (Twitter) posts.',
                            'Invited testers only. Use an approved X post from your host.')
        html = html.replace('Paste a public X or Twitter post link, or a direct Twitter media link.',
                            'Paste an approved X or Twitter post link. Use only material you have permission to save.')
        html = html.replace('No sign-in required.', 'An invitation is required.').replace(
            'Direct links skip this step.', 'Direct media and shortened links are disabled.')
        body = html.encode()
        self.begin(200, 'text/html; charset=utf-8', len(body))
        self.wfile.write(body)

    def begin(self, status, kind, length, extra=None):
        if status in (200, 206) and kind in (*delivery.TYPES, 'application/zip'):
            if length is None:
                raise core.AppError('unknown_size')
            # Reject before committing headers. Interrupted transfers remain charged.
            self.server.gate.reserve(length, core.bandwidth)
            self.media_reserved = True
        super().begin(status, kind, length, extra)

    def serve_media(self, req, token):
        gate = self.server.gate
        if self.command == 'POST' and req.path == '/resolve':
            length = self.headers.get('Content-Length', '')
            if (self.headers.get_content_type() != 'application/x-www-form-urlencoded'
                    or len(self.headers.get_all('Content-Length', [])) != 1
                    or not re.fullmatch('[0-9]{1,5}', length) or int(length) > core.MAX_BODY):
                raise core.AppError('request')
            try:
                link = server.fields(self.rfile.read(int(length)).decode()).get('url','')
            except UnicodeError:
                raise core.AppError('request') from None
            return self.reply(gate.select(token, link.strip()))
        if self.command == 'POST' and req.path == '/bundle':
            items = self.read_bundle()
            if not isinstance(items, list) or not 2 <= len(items) <= core.MAX_ITEMS:
                raise core.AppError('bundle')
            files = []
            for item in items:
                if not isinstance(item, dict):
                    raise core.AppError('bundle')
                file = gate.file(token, item.get('url'))
                files.append(dict(url=file.url, post=file.post, index=file.index))
            return delivery.bundle(self, files)
        if self.command != 'GET' or req.path not in ('/metadata','/stream','/image','/download'):
            raise core.AppError('missing')
        file = gate.file(token, server.fields(req.query).get('url'))
        if req.path == '/metadata':
            mime, size = delivery.inspect_file(file.url)
            return self.reply({'format':mime.split('/')[1].upper(), 'bytes':size})
        return delivery.deliver(self, file, req.path[1:])


class Render(Friends):
    # Only for the Render web-service ingress. Direct TLS is used by the local test harness.
    setup = server.Handler.setup
    finish = server.Handler.finish

    def trusted_transport(self):
        return self.headers.get_all('X-Forwarded-Proto') == ['https']


def serve():
    host = os.environ['RENDER_EXTERNAL_HOSTNAME']
    if os.environ.get('RENDER') != 'true' or not re.fullmatch(r'[a-z0-9-]+\.onrender\.com', host):
        raise ValueError('Expected the Render-provided hostname on Render')
    from accounts import Directory
    try:
        records = Directory(os.environ['MR_DATABASE_URL'], os.environ['MR_OWNER_SHA256'],
                            os.environ['MR_LOOKUP_KEY'], os.getenv('MR_INVITES', ''))
    except Exception:
        raise SystemExit('Invitation database unavailable. Check private configuration.') from None
    gate = ManagedGate('https://' + host, records, os.getenv('MR_POST_IDS',''))
    with server.Server(('0.0.0.0', int(os.environ['PORT'])), Render) as httpd:
        httpd.gate = gate
        httpd.serve_forever()


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO)
    serve()
