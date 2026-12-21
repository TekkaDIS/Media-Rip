"""Single-owner invitation directory. PostgreSQL is authoritative, including on logout."""

import hashlib
import hmac
import logging
import re
import secrets
import threading
import unicodedata
from contextlib import contextmanager
from datetime import UTC, date, datetime

import psycopg
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from psycopg.rows import dict_row

import core

logger = logging.getLogger(__name__)
core.ERRORS.update(
    {
        "directory": (503, "Access records are unavailable. Please retry shortly."),
        "owner": (403, "Owner access required."),
        "reauth": (403, "Check your owner password and try again."),
        "password": (
            400,
            "Use 16–128 characters, with a mix of letters, numbers and symbols or a long passphrase. Avoid repeated patterns and names.",
        ),
        "match": (400, "Passwords do not match."),
        "duplicate": (409, "Choose a different name or password."),
        "nickname": (400, "Use a name of 1–40 characters."),
        "expiry": (400, "Choose today or a later date."),
        "full": (409, "The 32 invitation limit has been reached."),
        "changed": (409, "This invitation changed. Refresh and try again."),
    }
)
HASHER = PasswordHasher(time_cost=3, memory_cost=32768, parallelism=1)
HASH_SLOTS = threading.BoundedSemaphore(2)
DB_SLOTS = threading.BoundedSemaphore(6)


def strong(value, name):
    if (
        not isinstance(value, str)
        or value != value.strip()
        or not 16 <= len(value) <= 128
    ):
        return False
    lower = value.casefold()
    classes = sum(
        bool(re.search(p, value)) for p in ("[a-z]", "[A-Z]", "[0-9]", "[^a-zA-Z0-9 ]")
    )
    return (
        all(c.isprintable() for c in value)
        and len(set(lower)) >= 9
        and (classes >= 3 or (len(value) >= 24 and len(set(lower.split())) >= 4))
        and not re.search(
            r"password|letmein|qwerty|123456|abcdef|mediarip|(.{1,12})\1{2,}", lower
        )
        and not (len(name) >= 4 and name.casefold() in lower)
    )


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def utc(value):
    return value.isoformat() if value else None


class Directory:
    def __init__(self, dsn, owner, key, legacy="", *, local=False):
        if (
            not re.fullmatch("[0-9a-f]{64}", owner)
            or not re.fullmatch("[0-9a-f]{64}", key)
            or owner == key
        ):
            raise ValueError("Invalid owner or lookup configuration")
        self.dsn, self.owner, self.key = dsn, owner, bytes.fromhex(key)
        self.tls = (
            {}
            if local
            else {
                "sslmode": "verify-full",
                "sslrootcert": "system",
                "channel_binding": "require",
            }
        )
        self.reauth = core.Window(5)
        self.admin_rate = core.Window(40)
        old = set(legacy.split(",")) if legacy else set()
        if len(old) > 32 or any(not re.fullmatch("[0-9a-f]{64}", v) for v in old):
            raise ValueError("Invalid migration configuration")
        with self.db() as db:
            db.execute("SELECT pg_advisory_xact_lock(4152026)")
            if local:
                from pathlib import Path

                db.execute(Path(__file__).with_name("schema.sql").read_text())
            # A tombstone marker prevents a deleted legacy invite from returning on deploy.
            row = db.execute("SELECT * FROM mr_config").fetchone()
            if not row:
                db.execute(
                    "INSERT INTO mr_config VALUES (true,%s,%s)",
                    (self.tag("key"), self.tag(owner)),
                )
                for n, verifier in enumerate(sorted(old - {owner}), 1):
                    db.execute(
                        """INSERT INTO mr_friends(id,name,tag,enabled)
                                  VALUES(%s,%s,%s,true)""",
                        (
                            secrets.token_hex(12),
                            f"Imported friend {n}",
                            self.tag(verifier),
                        ),
                    )
            elif row["key_check"] != self.tag("key"):
                raise ValueError("Check the original directory key")
            elif row["owner_check"] != self.tag(owner):
                db.execute("DELETE FROM mr_sessions WHERE actor='owner'")
                db.execute("UPDATE mr_config SET owner_check=%s", (self.tag(owner),))
            if db.execute(
                "SELECT 1 FROM mr_friends WHERE tag=%s", (self.tag(owner),)
            ).fetchone():
                raise ValueError("Owner credential overlaps an invitation")

    @contextmanager
    def db(self):
        try:
            with (
                core.slot(DB_SLOTS),
                psycopg.connect(
                    self.dsn,
                    **self.tls,
                    row_factory=dict_row,
                    connect_timeout=8,
                    prepare_threshold=None,
                ) as db,
            ):
                db.execute("SET LOCAL statement_timeout='6s'")
                db.execute("SET LOCAL timezone='UTC'")
                yield db
        except psycopg.errors.UniqueViolation:
            raise core.AppError("duplicate") from None
        except psycopg.Error:
            raise core.AppError("directory") from None

    def tag(self, value):
        # Keyed lookup avoids storing fast, unsalted password hashes in PostgreSQL.
        return hmac.digest(self.key, value.encode(), "sha256").hex()

    def is_owner(self, password):
        return (
            isinstance(password, str)
            and bool(re.fullmatch("[A-Za-z0-9_-]{43}", password))
            and hmac.compare_digest(digest(password), self.owner)
        )

    def login(self, password, ttl, capacity):
        tag = self.tag(digest(password))
        owner = self.is_owner(password)
        with self.db() as db:
            row = db.execute("SELECT * FROM mr_friends WHERE tag=%s", (tag,)).fetchone()
            if not owner:
                with core.slot(HASH_SLOTS):
                    if row and row["password_hash"]:
                        try:
                            HASHER.verify(row["password_hash"], password)
                        except VerifyMismatchError:
                            return None
                    else:
                        # Same work for unknown credentials. Upgrade old random tokens on first use.
                        encoded = HASHER.hash(password)
                        if not row or not re.fullmatch("[A-Za-z0-9_-]{43}", password):
                            return None

            db.execute("SELECT pg_advisory_xact_lock(4152026)")
            self.prune(db)
            if owner:
                actor = "owner"
            else:
                actor = row["id"]
                if not row["password_hash"]:
                    db.execute(
                        "UPDATE mr_friends SET password_hash=%s WHERE id=%s AND tag=%s",
                        (encoded, actor, tag),
                    )
                if not db.execute(
                    """UPDATE mr_friends SET last_login=now() WHERE id=%s AND tag=%s
                                  AND enabled AND (expiry IS NULL OR expiry>=current_date)""",
                    (actor, tag),
                ).rowcount:
                    return None
            # One of the available seats is always reserved for the owner.
            if not owner:
                others = db.execute(
                    "SELECT count(*) AS n FROM mr_sessions WHERE actor NOT IN ('owner',%s)",
                    (actor,),
                ).fetchone()["n"]
                if others >= capacity - 1:
                    raise core.AppError("busy")
            nonce = secrets.token_urlsafe(32)
            token = nonce + "." + self.tag("session:" + nonce)
            db.execute(
                """INSERT INTO mr_sessions(actor,fingerprint,ends)
                       VALUES(%s,%s,now()+%s * interval '1 second')
                       ON CONFLICT(actor) DO UPDATE SET fingerprint=excluded.fingerprint,
                       started=now(), ends=excluded.ends""",
                (actor, digest(token), ttl),
            )
        return token

    @staticmethod
    def prune(db):
        db.execute("""DELETE FROM mr_sessions s WHERE ends<=now() OR (actor<>'owner' AND NOT EXISTS
                   (SELECT 1 FROM mr_friends f WHERE f.id=s.actor AND enabled
                    AND (expiry IS NULL OR expiry>=current_date)))""")

    def session(self, token, revoke=False):
        if not re.fullmatch(
            r"[A-Za-z0-9_-]{43}\.[0-9a-f]{64}", token
        ) or not hmac.compare_digest(token[44:], self.tag("session:" + token[:43])):
            return None
        with self.db() as db:
            if revoke:
                db.execute(
                    "DELETE FROM mr_sessions WHERE fingerprint=%s", (digest(token),)
                )
                return None
            row = db.execute(
                """SELECT actor FROM mr_sessions WHERE fingerprint=%s AND ends>now()
                             AND (actor='owner' OR EXISTS (SELECT 1 FROM mr_friends WHERE id=actor
                             AND enabled AND (expiry IS NULL OR expiry>=current_date)))""",
                (digest(token),),
            ).fetchone()
            return row["actor"] if row else None

    def admin(self, token, data=None):
        self.admin_rate.take()
        with self.db() as db:
            db.execute("SELECT pg_advisory_xact_lock(4152026)")
            if not db.execute(
                """SELECT 1 FROM mr_sessions WHERE actor='owner'
                              AND fingerprint=%s AND ends>now() FOR UPDATE""",
                (digest(token),),
            ).fetchone():
                raise core.AppError("owner")
            self.prune(db)
            if data is not None:
                self.change(db, data)
            rows = db.execute("""SELECT id,name,created,last_login,enabled,expiry,revision,started,ends,
                              coalesce(expiry<current_date,false) AS expired
                              FROM mr_friends LEFT JOIN mr_sessions ON id=actor ORDER BY created,id""").fetchall()
            own = db.execute(
                "SELECT started,ends FROM mr_sessions WHERE actor='owner'"
            ).fetchone()
            for row in [*rows, own]:
                for k, v in row.items():
                    if isinstance(v, date):
                        row[k] = utc(v)
        if data is not None:
            logger.info("owner invitation action=%s", data["action"])
        return {"friends": rows, "owner": own}

    def change(self, db, data):
        if not isinstance(data, dict):
            raise core.AppError("request")
        action = data.get("action")
        if action not in (
            "create",
            "reset",
            "disable",
            "enable",
            "remove",
            "disconnect",
        ):
            raise core.AppError("request")
        keys = {"action"}
        if action == "create":
            keys.update(("name", "expiry", "enabled"))
        else:
            keys.update(("id", "revision", "confirmed"))
        if action in ("create", "reset"):
            keys.update(("password", "confirmation"))
        if action in ("reset", "remove"):
            keys.add("ownerPassword")
        if set(data) != keys:
            raise core.AppError("request")
        if action in ("reset", "remove"):
            self.reauth.take()
            if not self.is_owner(data["ownerPassword"]):
                logger.warning("owner reauthentication failed")
                raise core.AppError("reauth")
        if action == "create":
            if type(data["enabled"]) is not bool or not isinstance(data["name"], str):
                raise core.AppError("request")
            name = unicodedata.normalize("NFC", data["name"].strip())
            if not 1 <= len(name) <= 40 or not name.isprintable():
                raise core.AppError("nickname")
            try:
                expiry = (
                    None if data["expiry"] == "" else date.fromisoformat(data["expiry"])
                )
                if expiry and (
                    expiry.isoformat() != data["expiry"]
                    or expiry < datetime.now(UTC).date()
                ):
                    raise ValueError
            except (TypeError, ValueError):
                raise core.AppError("expiry") from None
            if db.execute("SELECT count(*) AS n FROM mr_friends").fetchone()["n"] >= 32:
                raise core.AppError("full")
            actor = secrets.token_hex(12)
        else:
            actor = data["id"]
            if (
                data["confirmed"] is not True
                or not isinstance(actor, str)
                or not re.fullmatch("[0-9a-f]{24}", actor)
                or type(data["revision"]) is not int
                or not 1 <= data["revision"] <= 2147483647
            ):
                raise core.AppError("request")
            row = db.execute(
                "SELECT name FROM mr_friends WHERE id=%s AND revision=%s",
                (actor, data["revision"]),
            ).fetchone()
            if not row:
                raise core.AppError("changed")
            name = row["name"]
        if action in ("create", "reset"):
            pw = data["password"]
            if pw != data["confirmation"]:
                raise core.AppError("match")
            if self.is_owner(pw):
                raise core.AppError("duplicate")
            if not strong(pw, name):
                raise core.AppError("password")
            tag = self.tag(digest(pw))
            if db.execute("SELECT 1 FROM mr_friends WHERE tag=%s", (tag,)).fetchone():
                raise core.AppError("duplicate")
            with core.slot(HASH_SLOTS):
                encoded = HASHER.hash(pw)
            if action == "create":
                db.execute(
                    """INSERT INTO mr_friends(id,name,tag,password_hash,enabled,expiry)
                           VALUES(%s,%s,%s,%s,%s,%s)""",
                    (actor, name, tag, encoded, data["enabled"], expiry),
                )
                return
            db.execute(
                "UPDATE mr_friends SET tag=%s,password_hash=%s WHERE id=%s",
                (tag, encoded, actor),
            )
        elif action == "remove":
            db.execute("DELETE FROM mr_friends WHERE id=%s", (actor,))
        elif action in ("enable", "disable"):
            db.execute(
                "UPDATE mr_friends SET enabled=%s WHERE id=%s",
                (action == "enable", actor),
            )
        db.execute("DELETE FROM mr_sessions WHERE actor=%s", (actor,))
        db.execute("UPDATE mr_friends SET revision=revision+1 WHERE id=%s", (actor,))


def respond(handler, req, token):
    import json

    from server import ROOT

    if req.query:
        raise core.AppError("request")
    if handler.command == "GET" and req.path in ("/admin", "/admin.js", "/admin.css"):
        file, mime = {
            "/admin": ("admin.html", "text/html"),
            "/admin.js": ("admin.js", "text/javascript"),
            "/admin.css": ("admin.css", "text/css"),
        }[req.path]
        content = (ROOT / file).read_bytes()
        handler.begin(200, mime + "; charset=utf-8", len(content))
        return handler.wfile.write(content)
    if req.path != "/admin/invitations":
        raise core.AppError("missing")
    data = None
    if handler.command == "POST":
        # Along with exact Origin, no CORS, SameSite=Strict and JSON-only requests,
        # this header prevents a cross-site form from invoking a mutation.
        h = handler.headers
        if h.get_all("X-MediaRip-Admin") != ["1"]:
            raise core.AppError("owner")
        if (
            h.get_content_type() != "application/json"
            or len(h.get_all("Content-Length", [])) != 1
            or not re.fullmatch("[0-9]{1,4}", h["Content-Length"])
            or int(h["Content-Length"]) > 4096
        ):
            raise core.AppError("request")
        try:
            data = json.loads(
                handler.rfile.read(int(h["Content-Length"])).decode("utf8")
            )
            if not isinstance(data, dict):
                raise core.AppError("request")
        except (ValueError, RecursionError):
            raise core.AppError("request") from None
    return handler.reply(handler.server.gate.directory.admin(token, data))
