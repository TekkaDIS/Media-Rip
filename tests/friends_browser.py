"""Serve the friends handler with TLS on loopback. Stub only the remote HTTP transport."""
import json
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import patch
from playwright.sync_api import sync_playwright, expect
from tests.test_beta import start
from tests.test_http import POST, PHOTO, Response
from tests.browser import exercise, png
import friends
import core
import samples

SECOND = PHOTO.replace('Example','Second')
PORTRAIT = png(240,360,(141,32,57))


def test_release(browser, srv, pw, width, out, files):
    base = srv.gate.origin
    page = browser.new_page(viewport={'width':width,'height':830},ignore_https_errors=True,
                            is_mobile=width<600,has_touch=width<600,
                            permissions=['clipboard-read','clipboard-write'])
    page.set_default_timeout(8000)
    errors = []
    pending = set()
    def check_probe(request):
        if '/metadata?' in request.url:
            pending.add(request)
            if len(pending)>1:
                errors.append('concurrent metadata requests')
    page.on('request',check_probe)
    page.on('requestfinished',lambda r: pending.discard(r))
    page.on('requestfailed',lambda r: pending.discard(r))
    page.on('pageerror',lambda e:errors.append(e))
    page.on('request',lambda r:errors.append('unexpected host') if not r.url.startswith(base+'/') else None)
    def snap(label):
        assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
        if out:
            page.screenshot(path=out/f'{width}-{label}.png',full_page=True)
    page.goto(base)
    snap('login')
    for value in ('wrong',pw):
        page.fill('#password',value)
        with page.expect_navigation():
            page.click('.access button')
        if value != pw:
            expect(page.locator('[role=alert]')).to_contain_text('Invalid')
            snap('error')
    page.reload()
    expect(page.locator('#beta')).to_be_visible()
    snap('home')
    page.click('#help-button')
    expect(page.locator('dialog[aria-labelledby=instructions]')).to_contain_text('public X or Twitter post link')
    snap('help')
    page.keyboard.press('Escape')
    page.click('#report')
    page.fill('#note','Could the quality menu show more detail?')
    page.click('#copy-report')
    assert page.evaluate('navigator.clipboard.readText()').endswith('detail?')
    snap('feedback')
    page.click('#dismiss')
    page.fill('#lookup input','https://x.com/i/status/1')
    page.click('.go')
    expect(page.locator('#message')).to_contain_text('restricted')
    snap('denied')
    page.click('#clear')
    page.fill('#lookup input','https://mobile.twitter.com/i/status/222/photo/1?s=19')
    page.click('.go')
    photos = page.locator('article img')
    expect(photos).to_have_count(2)
    for i,width_px in enumerate((640,240)):
        assert photos.nth(i).evaluate('async i=>{await i.decode();return i.naturalWidth}') == width_px
    with page.expect_download() as bundle:
        page.click('#download-all')
    with zipfile.ZipFile(bundle.value.path()) as archive:
        assert [archive.read(n) for n in archive.namelist()] == [files[PHOTO], PORTRAIT]
    snap('photos')
    page.click('#clear')
    page.evaluate('s=>navigator.clipboard.writeText(s)','https://x.com/i/status/'+POST)
    page.click('#paste')
    expect(page.locator('#lookup input')).to_have_value('https://x.com/i/status/'+POST)
    page.click('.go')
    expect(page.locator('article')).to_have_count(2)
    assert page.locator('article img').evaluate('async im=>{await im.decode();return im.naturalWidth===640}')
    video = page.locator('article').last
    for i,(url,data) in enumerate(list(files.items())[1:]):
        if i:
            video.locator('select').select_option('1')
        exercise(page,video.locator('video'))
        expect(video.locator('.original')).to_have_attribute('href',url)
        expect(video.locator('dd[data-bytes]')).to_have_attribute('data-bytes',str(len(data)))
        expect(video.locator('dd').first).to_contain_text('320' if i else '640')
        video.locator('.copy').click()
        assert page.evaluate('navigator.clipboard.readText()')==url
        stream = video.locator('video').get_attribute('src')
        assert 'twimg' not in stream
        r = page.request.get(base+stream, headers={'Range':'bytes=60-159'})
        assert r.status==206 and r.body()==data[60:160]
        with page.expect_download() as f:
            video.locator('.save').click()
        assert f.value.path().read_bytes()==data
        with page.expect_download() as z:
            page.click('#download-all')
        with zipfile.ZipFile(z.value.path()) as archive:
            assert [archive.read(n) for n in archive.namelist()]==[files[PHOTO],data]
        snap('low' if i else 'high')
    with page.expect_download() as f:
        page.locator('.save').first.click()
    assert f.value.path().read_bytes()==files[PHOTO]
    limit=srv.gate.limit
    srv.gate.limit=srv.gate.used
    page.locator('.save').first.click()
    expect(page.locator('article .feedback').first).to_contain_text('allowance')
    snap('quota')
    srv.gate.limit=limit
    page.click('#beta form button')
    expect(page.locator('#password')).to_be_visible()
    assert page.request.get(base+stream).status==401
    assert not errors,errors
    page.close()
    print('PASS friends',width,flush=True)


if __name__=='__main__':
    out=Path(sys.argv[1]) if len(sys.argv)>1 else None
    if out:
        out.mkdir(parents=True,exist_ok=True)
    files={PHOTO:(samples.ROOT/samples.PHOTO).read_bytes()}
    for name in samples.VIDEOS:
        files['https://video.twimg.com/test/vid/'+name[9:-4]+'/a.mp4']=(samples.ROOT/name).read_bytes()
    def remote(url,method='GET',byte_range=None,timeout=None):
        if url==SECOND:
            return Response(PORTRAIT,'image/png',method=method)
        if url=='https://api.fxtwitter.com/i/status/222':
            items=[{'type':'photo','url':u} for u in (PHOTO,SECOND)]
            return Response(json.dumps({'tweet':{'id':'222','media':{'all':items}}}).encode(),'application/json')
        if url=='https://api.fxtwitter.com/i/status/1':
            return Response(b'{"code":403}', 'application/json')
        if url=='https://api.fxtwitter.com/i/status/'+POST:
            items=[{'type':'photo','url':PHOTO,'width':640,'height':360},
                   {'type':'video','duration':8,'variants':[{'url':u} for u in list(files)[1:]]}]
            return Response(json.dumps({'tweet':{'id':POST,'media':{'all':items}}}).encode(),'application/json')
        data=files[url]
        if url==PHOTO:
            return Response(data,'image/png',method=method)
        if not byte_range:
            return Response(data,'video/mp4',method=method)
        first,last=byte_range[6:].split('-')
        a,b=int(first),min(int(last or len(data)-1),len(data)-1)
        return Response(data[a:b+1],'video/mp4',status=206,span=f'bytes {a}-{b}/{len(data)}')
    with tempfile.TemporaryDirectory() as tmp,sync_playwright() as p,patch('core.open_url',side_effect=remote):
        srv,pw,_=start(tmp)
        srv.RequestHandlerClass=friends.Friends
        pg = None
        if '--managed' in sys.argv[2:]:
            import pgserver
            import secrets
            from accounts import Directory, digest
            pg = pgserver.get_server(tmp + '/db')
            records = Directory(pg.get_uri(),digest(secrets.token_urlsafe(32)),
                                secrets.token_hex(32),digest(pw),local=True)
            srv.gate = friends.ManagedGate(srv.gate.origin,records)
        else:
            srv.gate=friends.FriendsGate(srv.gate.origin,srv.gate.invites[0])
        try:
            browser=p.chromium.launch(executable_path=shutil.which('chromium'))
            for width in (1366,390,320):
                # Independent viewport cases must not consume each other’s per-user allowance.
                srv.gate.rate = core.Window(srv.gate.rate.limit)
                test_release(browser,srv,pw,width,out,files)
            browser.close()
        finally:
            srv.shutdown()
            srv.server_close()
            if pg:
                pg.cleanup()
