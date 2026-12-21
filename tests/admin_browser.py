"""Exercise owner and friend flows using a fresh local database. Never capture input values."""

import secrets
import shutil
import sys
import tempfile
from pathlib import Path

import pgserver
from playwright.sync_api import expect, sync_playwright

import friends
from accounts import Directory, digest
from tests.test_beta import start


def exercise(browser, srv, owner, width, out):
    origin = srv.gate.origin

    def page():
        return browser.new_page(
            viewport={"width": width, "height": 900 if width > 600 else 800},
            ignore_https_errors=True,
            is_mobile=width < 600,
            has_touch=width < 600,
            permissions=["clipboard-read", "clipboard-write"],
        )

    p = page()
    errors = []
    p.on("pageerror", lambda e: errors.append(e))

    def snap(name):
        assert p.evaluate(
            "document.documentElement.scrollWidth<=innerWidth && (!editor.open || editor.scrollWidth<=editor.clientWidth)"
        ), name
        if out:
            p.screenshot(
                path=out / f"{width}-{name}.png",
                full_page=True,
                mask=[p.locator("input[type=password]:visible")],
                mask_color="#303034",
            )

    def login(tab, key, path):
        tab.goto(origin)
        tab.fill("#password", key)
        tab.click(".access button")
        expect(tab).to_have_url(origin + path)

    def done(message):
        p.click("#save")
        expect(p.locator("#notice")).to_contain_text(message)
        assert p.evaluate('!document.querySelector("#password").value')

    login(p, owner, "/admin")
    expect(p.locator("#empty")).to_be_visible()
    snap("empty")
    p.click("#new")
    p.fill("#nickname", "Aster")
    snap("create")
    p.click("#generate")
    p.click("#copy")
    expect(p.locator("#clipboard")).to_contain_text("Copied")
    pw = p.evaluate("navigator.clipboard.readText()")
    p.evaluate("navigator.clipboard.writeText('')")
    assert len(pw) == 24
    done("created")
    f = page()
    login(f, pw, "/")
    expect(f.locator("#owner-link")).to_have_count(0)
    assert f.request.get(origin + "/admin/invitations").status == 403
    p.click("#new")
    p.fill("#nickname", "Juniper")
    p.select_option("#enabled", "no")
    p.fill("#expiry", "2036-10-18")
    p.click("#generate")
    p.fill("#confirm", "mismatch")
    p.click("#save")
    expect(p.locator("#warning")).to_contain_text("match")
    snap("mismatch")
    p.click("#generate")
    done("created")
    p.reload()
    expect(p.locator("article")).to_have_count(2)
    snap("list")
    p.click("#sessions")
    expect(p.locator("article")).to_have_count(2)
    snap("sessions")
    p.get_by_text("End session", exact=True).click()
    snap("disconnect")
    done("ended")
    assert f.request.get(origin + "/app.js").status == 401
    p.click("#friends")
    first = p.locator("article").first
    first.get_by_text("Reset password").click()
    snap("reset")
    p.click("#generate")
    p.fill("#owner", owner)
    done("changed")
    first.get_by_text("Disable", exact=True).click()
    done("disabled")
    first.get_by_text("Enable", exact=True).click()
    done("enabled")
    first.get_by_text("Remove").click()
    snap("remove")
    p.fill("#owner", owner)
    done("removed")
    expect(p.locator("article")).to_have_count(1)
    p.locator("nav a").click()
    expect(p.locator("#owner-link")).to_be_visible()
    assert p.evaluate("document.documentElement.scrollWidth<=innerWidth")
    if out:
        p.screenshot(path=out / f"{width}-owner.png", full_page=True)
    p.click("#owner-link")
    expect(p.locator("article")).to_have_count(1)
    p.click("nav button")
    expect(p.locator(".access")).to_be_visible()
    assert not errors
    f.close()
    p.close()
    print("PASS owner panel", width, flush=True)


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as api:
        browser = api.chromium.launch(executable_path=shutil.which("chromium"))
        for width in [1366, 390, 320]:
            with tempfile.TemporaryDirectory() as tmp:
                srv, pw, _ = start(tmp)
                pg = pgserver.get_server(tmp + "/db")
                try:
                    directory = Directory(
                        pg.get_uri(), digest(pw), secrets.token_hex(32), local=True
                    )
                    srv.RequestHandlerClass = friends.Friends
                    srv.gate = friends.ManagedGate(srv.gate.origin, directory, "")
                    exercise(browser, srv, pw, width, out)
                finally:
                    srv.shutdown()
                    srv.server_close()
                    pg.cleanup()
        browser.close()
