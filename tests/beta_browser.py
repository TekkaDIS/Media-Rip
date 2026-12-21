"""Run with python3 -m tests.beta_browser [capture_directory] after python3 samples.py."""
import base64
import hashlib
import subprocess
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlencode
from playwright.sync_api import sync_playwright, expect
from tests.test_beta import start
from tests.browser import exercise, selected
import samples


def verify(browser, srv, password, width, folder):
    base = srv.gate.origin
    page = browser.new_page(viewport={'width': width,'height': 820}, ignore_https_errors=True,
                            is_mobile=width<600, has_touch=width<600,
                            permissions=['clipboard-read','clipboard-write'])
    page.set_default_timeout(5500)
    errors, outside = [], []
    page.on('pageerror',lambda e: errors.append(e))
    page.on('request',lambda r: outside.append(r.url) if not r.url.startswith(base+'/') else None)

    def shot(label):
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'), label
        if folder:
            page.screenshot(path=folder / f'{width}-{label}.png', full_page=True)

    def login(value):
        page.fill('#password',value)
        with page.expect_navigation():
            page.click('.access button')

    page.goto(base)
    shot('login')
    login('wrong')
    expect(page.locator('[role=alert]')).to_contain_text('Invalid')
    shot('wrong')
    login(password)
    expect(page.locator('#beta')).to_be_visible()
    page.reload()
    expect(page.locator('#beta')).to_be_visible()
    shot('home')
    page.click('#help-button')
    shot('help')
    page.keyboard.press('Escape')
    page.click('#report')
    page.select_option('#topic',label='Playback')
    page.fill('#note','The sample paused when I switched quality.')
    page.click('#copy-report')
    assert page.evaluate('navigator.clipboard.readText()').endswith('quality.')
    shot('feedback')
    page.click('#dismiss')
    page.fill('#lookup input','https://example.org/')
    page.click('.go')
    expect(page.locator('#message')).to_contain_text('disabled')
    shot('restricted')
    page.click('#clear')
    page.evaluate("navigator.clipboard.writeText('samples')")
    page.click('#paste')
    expect(page.locator('#lookup input')).to_have_value('samples')
    page.click('.go')
    expect(page.locator('article')).to_have_count(2)
    assert page.locator('article img').evaluate('async im=>{await im.decode();return im.naturalWidth===640}')
    video = page.locator('article').last
    for i,name in enumerate(samples.VIDEOS):
        if i:
            video.locator('select').select_option(str(i))
        url = base + '/sample/' + name
        selected(video, url)
        exercise(page, video.locator('video'))
        expect(video.locator('dd').first).to_contain_text('320' if i else '640')
        blob = (samples.ROOT / name).read_bytes()
        resp = page.request.get(base+'/stream?'+urlencode({'url':url}), headers={'Range':'bytes=50-149'})
        assert resp.status==206 and resp.body()==blob[50:150]
        assert resp.headers['content-range']==f'bytes 50-149/{len(blob)}'
        assert page.request.get(url,headers={'Range':'bytes=99999999-'}).status==416
        with page.expect_download() as event:
            video.locator('.save').click()
        assert event.value.path().read_bytes()==blob
        with page.expect_download() as event:
            page.click('#download-all')
        with zipfile.ZipFile(event.value.path()) as archive:
            assert archive.read(name)==blob
            assert archive.read(samples.PHOTO)==(samples.ROOT/samples.PHOTO).read_bytes()
        shot('low' if i else 'high')
    with page.expect_download() as event:
        page.locator('.save').first.click()
    assert event.value.path().read_bytes()==(samples.ROOT/samples.PHOTO).read_bytes()
    limit = srv.gate.limit
    srv.gate.limit = srv.gate.used
    with page.expect_response('**/download?*') as event:
        page.locator('.save').first.click()
    assert event.value.status==429
    expect(page.locator('article .feedback').first).to_contain_text('allowance')
    shot('quota')
    srv.gate.limit = limit
    page.click('#beta form button')
    expect(page.locator('#password')).to_be_visible()
    assert page.request.get(base+'/app.js').status==401
    assert not errors and not outside, (errors,outside)
    page.close()
    print('PASS local TLS beta', width, flush=True)


if __name__ == '__main__':
    folder = Path(sys.argv[1]) if len(sys.argv)>1 else None
    if folder:
        folder.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as p:
        srv,pw,_ = start(temp)
        try:
            pem = subprocess.check_output(['openssl','x509','-in',temp+'/test.pem','-pubkey','-noout'])
            der = subprocess.check_output(['openssl','pkey','-pubin','-outform','DER'], input=pem)
            pin = base64.b64encode(hashlib.sha256(der).digest()).decode()
            browser = p.chromium.launch(executable_path=shutil.which('chromium'),
                args=['--ignore-certificate-errors-spki-list='+pin])
            for width in (1366,390,320):
                verify(browser,srv,pw,width,folder)
            browser.close()
        finally:
            srv.shutdown()
            srv.server_close()
