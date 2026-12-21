"""Local TLS boundary tests with random invitations and an ephemeral test CA."""
import hashlib
import http.client
import secrets
import ssl
import subprocess
import tempfile
import threading
import unittest
from urllib.parse import urlencode

import beta
import core


def start(folder):
    key, cert = folder + '/test.key', folder + '/test.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1',
                    '-subj','/CN=localhost','-addext','subjectAltName=IP:127.0.0.1',
                    '-keyout',key,'-out',cert], stderr=subprocess.DEVNULL, check=True)
    password = secrets.token_urlsafe(32)
    server = beta.local_server(0, cert, key, hashlib.sha256(password.encode()).hexdigest())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, password, ssl.create_default_context(cafile=cert)


class BetaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.srv, cls.password, cls.ctx = start(cls.temp.name)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.temp.cleanup()

    def setUp(self):
        self.g = self.srv.gate
        self.g.attempts = core.Window(10)
        self.g.sessions.clear()

    def request(self, path, body=None, cookie='', **headers):
        conn = http.client.HTTPSConnection(*self.srv.server_address, context=self.ctx, timeout=4)
        h = {'Origin':self.g.origin, 'Content-Type':'application/x-www-form-urlencoded',
             'Cookie':cookie, **headers}
        conn.request('POST' if body is not None else 'GET', path, body, h)
        r = conn.getresponse()
        data = r.read()
        conn.close()
        self.assertIn('noindex', r.headers['X-Robots-Tag'])
        self.assertIn('no-store', r.headers['Cache-Control'])
        self.assertIn('max-age', r.headers['Strict-Transport-Security'])
        return r.status, data, r.headers

    def login(self):
        status, _, headers = self.request('/login', urlencode({'password':self.password}))
        self.assertEqual(status, 303)
        value = headers['Set-Cookie']
        for bit in ['__Host-', 'Secure', 'HttpOnly', 'SameSite=Strict', 'Path=/']:
            self.assertIn(bit, value)
        return value.split(';')[0]

    def test_guard(self):
        for path in ('/resolve','/metadata','/stream','/image','/download','/bundle',
                     '/sample/mediarip-pattern.png','/app.js','/beta.py','/.env'):
            self.assertEqual(self.request(path, '' if path == '/bundle' else None)[0], 401)
        self.assertIn(b'Invitation password',self.request('/')[1])
        self.assertEqual(self.request('/', Host='invalid.local')[0],400)

    def test_origin_login_limit(self):
        self.assertEqual(self.request('/login','',Origin='https://example.org')[0],403)
        self.g.attempts = core.Window(2)
        for code in (401,401,429):
            self.assertEqual(self.request('/login','password=wrong')[0],code)

    def test_session(self):
        old = self.login()
        cookie = self.login()
        self.assertEqual(self.request('/app.js', cookie=old)[0],401)
        self.assertEqual(self.request('/app.js', cookie=cookie)[0],200)
        self.assertEqual(self.request('/logout','',cookie,Origin='null')[0],403)
        self.assertEqual(self.request('/logout','',cookie)[0],303)
        self.assertEqual(self.request('/app.js', cookie=cookie)[0],401)
        cookie = self.login()
        k = cookie.split('=')[1]
        self.g.sessions[k] = ('expired',0)
        self.assertEqual(self.request('/app.js', cookie=cookie)[0],401)

    def test_locked_sources(self):
        cookie = self.login()
        for path in ('/resolve?url=https://x.com/i/status/1','/download?url=https://video.twimg.com/test.mp4',
                     '/sample/../beta.py','/stream?url=https://example.org','/image?url=file:///etc/passwd'):
            self.assertEqual(self.request(path, cookie=cookie)[0],403)
        self.assertEqual(self.request('/bundle','items=[]',cookie)[0],403)

    def test_quotas(self):
        cookie = self.login()
        self.g.rate = core.Window(1)
        self.assertEqual(self.request('/resolve?url=samples',cookie=cookie)[0],200)
        self.assertEqual(self.request('/resolve?url=samples',cookie=self.login())[0],429)
        self.g.rate = core.Window(60)
        self.g.reserve(self.g.limit)
        with self.assertRaisesRegex(core.AppError,'quota'):
            self.g.reserve(1)
        self.g.day -= 1
        self.g.reserve(1)
        self.assertEqual(self.g.used,1)

    def test_capacity_and_restart_revocation(self):
        second = secrets.token_urlsafe(32)
        digest = hashlib.sha256(second.encode()).hexdigest()
        g = beta.Gate(self.g.origin, self.g.invites[0]+','+digest)
        g.capacity = 1
        token = g.access(password=self.password)
        with self.assertRaisesRegex(core.AppError,'busy'):
            g.access(password=second)
        fresh = beta.Gate(self.g.origin,digest)
        self.assertIsNone(fresh.access(token))
        self.assertIsNone(fresh.access(password=self.password))
        self.assertTrue(fresh.access(password=second))

    def test_plain_http_fails(self):
        conn = http.client.HTTPConnection(*self.srv.server_address, timeout=4)
        try:
            with self.assertRaises((ConnectionError,http.client.BadStatusLine)):
                conn.request('GET','/',headers={'X-Forwarded-Proto':'https'})
                conn.getresponse()
        finally:
            conn.close()

    def test_concurrent_reservations(self):
        from concurrent.futures import ThreadPoolExecutor
        g = beta.Gate(self.g.origin, self.g.invites[0])
        g.limit = 100
        def reserve(_):
            try:
                g.reserve(10)
                return True
            except core.AppError as e:
                self.assertEqual(e.code,'quota')
                return False
        with ThreadPoolExecutor(max_workers=6) as pool:
            self.assertEqual(sum(pool.map(reserve,range(40))),10)
        self.assertEqual(g.used,100)
