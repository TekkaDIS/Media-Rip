"""Local TLS and real disposable PostgreSQL. Never use hosted credentials."""

import json
import secrets
import tempfile
import unittest
from urllib.parse import urlencode

import core
import friends
from tests.test_beta import BetaTests as _BetaTests
from tests.test_beta import start

try:
    import pgserver

    from accounts import Directory, digest, strong
except ModuleNotFoundError:
    pgserver = None

request_tls = _BetaTests.request
del _BetaTests
API = "/admin/invitations"
HEADERS = {"X-MediaRip-Admin": "1", "Content-Type": "application/json"}


def random_password():
    while True:
        candidate = secrets.token_urlsafe(24) + "2#bQ"
        if strong(candidate, "Aster"):
            return candidate


@unittest.skipUnless(pgserver, "Install requirements-dev.txt for database tests")
class Accounts(unittest.TestCase):
    request = request_tls

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = tmp.name + "/db"
        self.srv, self.owner, self.ctx = start(tmp.name)
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.srv.RequestHandlerClass = friends.Friends
        self.legacy = secrets.token_urlsafe(32)
        self.pw = random_password()
        self.key = secrets.token_hex(32)
        self.boot()
        self.cookie = self.sign(self.owner, "/admin")

    def boot(self):
        self.pg = pgserver.get_server(self.folder)
        self.addCleanup(self.pg.cleanup)
        self.db = Directory(
            self.pg.get_uri(),
            digest(self.owner),
            self.key,
            digest(self.legacy) + "," + digest(self.owner),
            local=True,
        )
        self.g = self.srv.gate = friends.ManagedGate(self.srv.gate.origin, self.db, "")

    def sign(self, pw, redirect="/", status=303):
        code, _, headers = self.request("/login", urlencode({"password": pw}))
        self.assertEqual(code, status)
        if code == 303:
            self.assertEqual(headers["Location"], redirect)
            return headers["Set-Cookie"].split(";")[0]

    def call(self, data=None, status=200, **headers):
        code, body, _ = self.request(
            API,
            json.dumps(data) if data else None,
            self.cookie,
            **{**HEADERS, **headers},
        )
        self.assertEqual(code, status)
        self.assertTrue(
            all(
                s.encode() not in body
                for s in [
                    self.pw,
                    self.owner,
                    self.legacy,
                    self.key,
                    "argon2",
                    "fingerprint",
                    "password_hash",
                ]
            )
        )
        if code == 200:
            return json.loads(body)["friends"]

    def create(self, **kwargs):
        return dict(
            {
                "action": "create",
                "name": "Aster",
                "expiry": "",
                "enabled": True,
                "password": self.pw,
                "confirmation": self.pw,
            },
            **kwargs,
        )

    def edit(self, row, action, status=200, **args):
        return self.call(
            dict(
                action=action,
                id=row["id"],
                revision=row["revision"],
                confirmed=True,
                **args,
            ),
            status,
        )

    def denied(self, cookie):
        self.assertEqual(self.request("/app.js", cookie=cookie)[0], 401)

    def test_access(self):
        self.assertEqual(self.request(API)[0], 401)
        cookie = self.sign(self.legacy)
        for path in ("/admin", "/admin.js", "/admin.css", API):
            self.assertEqual(self.request(path, cookie=cookie)[0], 403)
        self.assertEqual(
            self.request(API, json.dumps(self.create()), cookie, **HEADERS)[0], 403
        )
        self.assertNotIn(b"owner-link", self.request("/", cookie=cookie)[1])
        self.assertIn(b"owner-link", self.request("/", cookie=self.cookie)[1])
        self.call(self.create(), 403, Origin="https://example.org")
        self.call(self.create(), 403, **{"X-MediaRip-Admin": "0"})
        self.call(self.create(role="owner"), 400)
        self.assertEqual(len(self.call()), 1)
        self.request("/logout", "", self.cookie)
        self.call(status=401)

    def test_password_policy(self):
        for pw in ("short", "passwordpassword123456!", "A1!B" * 8):
            self.call(self.create(password=pw, confirmation=pw), 400)
        self.call(self.create(confirmation="bad"), 400)
        self.call(self.create(expiry="2000-01-01"), 400)
        self.call(self.create(password=self.owner, confirmation=self.owner), 409)
        self.call(self.create(name="Aster"))
        self.call(self.create(name="Blue"), 409)
        with self.db.db() as db:
            row = db.execute(
                "select password_hash from mr_friends where name=%s", ("Aster",)
            ).fetchone()
            self.assertTrue(row["password_hash"].startswith("$argon2id$"))

    def test_management(self):
        r = self.call(self.create(enabled=False))[-1]
        self.sign(self.pw, status=401)
        r = self.edit(r, "enable")[-1]
        cookie = self.sign(self.pw)
        self.assertTrue(self.call()[-1]["started"])
        updated = self.edit(r, "disconnect")[-1]
        self.denied(cookie)
        self.edit(r, "disable", 409)
        cookie = self.sign(self.pw)
        r = self.edit(updated, "disable")[-1]
        self.denied(cookie)
        self.sign(self.pw, status=401)
        r = self.edit(r, "enable")[-1]
        cookie = self.sign(self.pw)
        nextpw = random_password()
        kw = {"password": nextpw, "confirmation": nextpw}
        self.edit(r, "reset", 403, ownerPassword=self.legacy, **kw)
        r = self.edit(r, "reset", ownerPassword=self.owner, **kw)[-1]
        self.denied(cookie)
        self.sign(self.pw, status=401)
        cookie = self.sign(nextpw)
        self.assertEqual(len(self.edit(r, "remove", ownerPassword=self.owner)), 1)
        self.denied(cookie)
        self.sign(nextpw, status=401)

    def test_restart(self):
        r = self.call()[0]
        self.edit(r, "remove", ownerPassword=self.owner)
        self.call(self.create())
        cookie = self.sign(self.pw)
        self.pg.cleanup()
        self.boot()
        self.assertEqual([row["name"] for row in self.call()], ["Aster"])
        self.assertEqual(self.request("/app.js", cookie=cookie)[0], 200)
        self.sign(self.legacy, status=401)
        self.sign(self.pw)
        self.denied(cookie)

    def test_expiry(self):
        self.call(self.create())
        cookie = self.sign(self.pw)
        with self.db.db() as db:
            db.execute("UPDATE mr_friends SET expiry=current_date-1")
        self.denied(cookie)
        self.sign(self.pw, status=401)
        self.assertTrue(self.call()[-1]["expired"])

    def test_limits(self):
        self.g.capacity = 2
        self.call(self.create())
        self.sign(self.pw)
        self.sign(self.legacy, status=503)
        r = self.call()[0]
        self.db.reauth = core.Window(1)
        self.edit(r, "remove", 403, ownerPassword=self.pw)
        self.edit(r, "remove", 429, ownerPassword=self.pw)
        self.g.attempts = core.Window(1)
        self.sign("wrong", status=401)
        self.sign("wrong", status=429)
