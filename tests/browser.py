"""Run directly. Default mocks every request. --live tests the running local server."""
import argparse
import binascii
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile
import zlib

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = 'http://127.0.0.1:3000'


def png(width, height, rgb):
    """Create a solid RGB PNG using only the standard library."""
    def chunk(tag, payload):
        return (struct.pack('>I', len(payload)) + tag + payload
                + struct.pack('>I', binascii.crc32(tag + payload)))

    pixels = (b'\0' + bytes(rgb) * width) * height
    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b''))


def fixtures(page):
    images = [f'https://pbs.twimg.com/media/test{i}?format=png&name=orig' for i in range(2)]
    media = {images[0]: png(100, 64, [66, 180, 132]), images[1]: png(80, 135, [114, 62, 207])}
    variants = []
    with tempfile.TemporaryDirectory() as temp:
        for i, (w, h) in enumerate([(640, 360), (320, 180), (160, 90)]):
            url = f'https://video.twimg.com/ext_tw_video/1/pu/vid/{w}x{h}/test.mp4'
            path = Path(temp) / f'{i}.mp4'
            subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i',
                            f'testsrc2=size={w}x{h}:rate=20', '-t', '5', '-an', '-threads', '1',
                            '-c:v', 'libx264', '-movflags', '+faststart', str(path)], check=True)
            media[url] = path.read_bytes()
            variants.append(dict(url=url, width=w, height=h, duration=5, bitrate=800000 // (i+1)))

    def item(post, index, kind, options):
        return dict(type=kind, postId=post, index=index, variants=options, **options[0])

    data = {
        '1': [item('1', i, 'image', [dict(url=url)]) for i, url in enumerate(images, 1)],
        '2': [item('2', 1, 'video', variants)],
        '3': [item('3', 1, 'animated', [dict(url=variants[0]['url'])])],
    }
    counts = {}
    failed = set()

    def intercept(route):
        request = route.request
        parsed = urlsplit(request.url)
        params = parse_qs(parsed.query)
        url = params.get('url', [''])[0]
        path = parsed.path
        if parsed.hostname == 'pbs.twimg.com':
            if request.url == images[1]:  # trigger the same-origin fallback
                return route.fulfill(status=403)
            return route.fulfill(body=media[request.url], content_type='image/png')
        if parsed.hostname != '127.0.0.1':
            return route.abort()
        if path in ('/', '/app.js', '/styles.css', '/favicon.svg', '/mark.svg'):
            return route.fulfill(path=ROOT / ('index.html' if path == '/' else path[1:]))
        if path == '/resolve':
            post = url.rsplit('/', 1)[-1]
            if post in data:
                return route.fulfill(json=data[post])
            return route.fulfill(status=429, json={'error': {'code': 'rate_limit',
                                  'message': 'Too many requests. Please try again later.'}})
        if path in failed:
            return route.fulfill(status=502, json={'error': {'code': 'provider',
                                  'message': 'Provider unavailable. Try again later.'}})
        if path == '/metadata':
            counts[url] = counts.get(url, 0) + 1
            return route.fulfill(json={'format': 'PNG' if url in images else 'MP4',
                                       'bytes': len(media[url])})
        if path == '/image':
            return route.fulfill(body=media[url], content_type='image/png')
        if path == '/stream':
            content = media[url]
            start, end = request.headers.get('range', 'bytes=0-')[6:].split('-')
            first, last = int(start), min(int(end or len(content)-1), len(content)-1)
            return route.fulfill(status=206, content_type='video/mp4', body=content[first:last+1],
                                 headers={'Accept-Ranges': 'bytes',
                                          'Content-Range': f'bytes {first}-{last}/{len(content)}'})
        return route.fulfill(status=404)

    page.route('**/*', intercept)
    # Resolve a real response, then deliberately hold it beyond later requests.
    # Ignore AbortSignal once held to exercise stale-response guards too.
    page.add_init_script("""const nativeFetch = window.fetch
    window.fetch = async (...args) => {
        const response = await nativeFetch(...args)
        if (window.hold && decodeURIComponent(String(args[0])).includes(window.hold)) {
            window.hold = ''
            await new Promise(resolve => {window.release = resolve})
        }
        return response
    }""")
    return images, variants, media, counts, failed


def submit(page, post, count):
    page.locator('#lookup input').fill('https://x.com/i/status/' + post)
    page.locator('.go').click()
    cards = page.locator('article')
    expect(cards).to_have_count(count, timeout=25000)
    return cards


def layout(page):
    assert page.evaluate('''document.documentElement.scrollWidth <= innerWidth &&
        [...document.querySelectorAll("article, dt, dd, select, .save, .copy")].every(el => {
          const rect = el.getBoundingClientRect()
          return rect.left >= -1 && rect.right <= innerWidth + 1
        })'''), page.viewport_size


def selected(card, url):
    expect(card.locator('a[target="_blank"]')).to_have_attribute('href', url)
    href = urlsplit(card.locator('.save').get_attribute('href'))
    assert href.path == '/download' and parse_qs(href.query)['url'] == [url]
    video = card.locator('video')
    if video.count():
        assert parse_qs(urlsplit(video.get_attribute('src')).query)['url'] == [url]


def wait_until(page, predicate, arg=None):
    # Evaluate via the automation context, without requiring unsafe-eval in the app.
    for _ in range(200):
        if page.evaluate(predicate, arg):
            return
        page.wait_for_timeout(75)
    raise AssertionError(predicate)


def exercise(page, node):
    """Require advancing presented frames and time before and after a real seek."""
    node.scroll_into_view_if_needed()
    node.evaluate('v => {window.v=v; v.muted=true; return v.play()}')
    wait_until(page, 'v.currentTime > .35 && v.getVideoPlaybackQuality().totalVideoFrames > 2')
    position = node.evaluate('v=>{v.pause();v.volume=.42;v.muted=false;return v.currentTime}')
    page.wait_for_timeout(200)
    assert node.evaluate('(v,t)=>v.paused && v.currentTime===t && v.volume===.42 && !v.muted', position)
    node.evaluate('v=>{v.currentTime=v.duration*.7}')
    wait_until(page, '!v.seeking && Math.abs(v.duration*.7-v.currentTime)<.15')
    node.evaluate('v=>{window.before=v.getVideoPlaybackQuality().totalVideoFrames;return v.play()}')
    wait_until(page, 'v.currentTime>v.duration*.7+.3 && v.getVideoPlaybackQuality().totalVideoFrames>before+1')
    assert node.evaluate('async v=>{await v.requestFullscreen();return document.fullscreenElement===v}')
    page.evaluate('document.exitFullscreen()')
    wait_until(page, '!document.fullscreenElement')
    seconds = node.evaluate('v=>{v.pause();return v.currentTime}')
    print('    playback, pause, volume, seek and fullscreen verified at', round(seconds, 2), 'seconds')
    return seconds


def offline(page):
    images, variants, media, counts, failed = fixtures(page)
    page.goto(BASE)
    for scheme in ('light', 'dark'):
        page.emulate_media(color_scheme=scheme, reduced_motion='reduce')
        page.reload()
        assert page.evaluate('getComputedStyle(document.body).backgroundColor') == 'rgb(13, 13, 15)'
        expect(page.locator('#theme')).to_have_count(0)
        expect(page.locator('h1')).to_have_text('Rip it.')
        assert page.title().startswith('MediaRip')
        page.locator('.brand img').evaluate('image=>image.decode()')
        assert page.locator('#paste').evaluate('el=>getComputedStyle(el).transitionDuration') == '0s'
        page.locator('#help-button').click()
        expect(page.locator('dialog')).to_be_visible()
        page.keyboard.press('Escape')
        expect(page.locator('dialog')).to_be_hidden()
    for width in (320, 390, 768, 1280, 1440):
        page.set_viewport_size({'width': width, 'height': 800})
        layout(page)
        assert page.locator('.brand img').evaluate('im=>im.clientWidth>=32 && im.naturalWidth>0')
        for selector in ('#help-button', '#paste', '.go'):
            box = page.locator(selector).bounding_box()
            assert box['height'] >= 44 and box['width'] >= 44
    page.evaluate("navigator.clipboard.writeText('https://x.com/i/status/1')")
    page.locator('#paste').click()
    expect(page.locator('#lookup input')).to_have_value('https://x.com/i/status/1')
    cards = submit(page, '1', 2)
    expect(page.locator('#download-all')).to_be_visible()
    for i, url in enumerate(images):
        card = cards.nth(i)
        expect(card.locator('dd[data-bytes]')).to_have_attribute('data-bytes', str(len(media[url])))
        image = card.locator('img')
        if i == 1:
            expect(image).to_have_attribute('src', re.compile(r'/image\?'))
        image.evaluate('i=>i.decode()')
        assert image.evaluate('i=>[i.naturalWidth,i.naturalHeight]') == [[100,64],[80,135]][i]
        selected(card, url)
    for width in (320, 375, 768, 1280):
        page.set_viewport_size({'width': width, 'height': 800})
        layout(page)
    failed.update(['/download', '/bundle'])
    cards.first.locator('.save').click()
    expect(cards.first.locator('.feedback.failed')).to_contain_text('Provider unavailable')
    page.locator('#download-all').click()
    expect(page.locator('#bundle-status.failed')).to_contain_text('Provider unavailable')
    expect(cards).to_have_count(2)
    failed.clear()
    page.locator('#clear').click()
    expect(cards).to_have_count(0)
    expect(page.locator('#lookup input')).to_have_value('')
    print('  PASS two photos, CDN fallback, responsive layout, theme, paste, reset and transfer errors')

    page.evaluate("window.hold='/320x180/'")
    card = submit(page, '2', 1)
    wait_until(page, 'typeof window.release==="function"')
    selector = card.locator('select')
    expect(selector.locator('option')).to_have_count(3)
    selected(card, variants[0]['url'])
    previous = exercise(page, card.locator('video'))
    selector.select_option(index=1)
    selector.select_option(index=2)
    current = variants[2]['url']
    selected(card, current)
    wait_until(page, 'document.querySelector("video").videoWidth===160')
    page.evaluate('window.release()')
    expect(card.locator('dd[data-bytes]')).to_have_attribute('data-bytes', str(len(media[current])))
    expect(card.locator('dl')).to_contain_text(re.compile(r'160\s*×\s*90'))
    card.locator('.copy').click()
    wait_until(page, 'async expected=>await navigator.clipboard.readText()===expected', arg=current)
    assert all(counts.get(v['url']) == 1 for v in variants)
    selected(card, current)
    assert card.locator('video').evaluate('v=>v.paused && v.volume===.42')
    print('  PASS variant selection, late headers, lookup deduplication and copy')
    page.locator('#clear').click()
    failed.update(['/metadata', '/stream'])
    single = submit(page, '3', 1)
    expect(single.locator('select')).not_to_be_visible()
    expect(single.locator('.playback.failed')).to_be_visible()
    expect(single.locator('dl')).to_contain_text('Unavailable')
    selected(single, variants[0]['url'])
    page.locator('#clear').click()
    page.evaluate("window.hold='status/2';window.release=null")
    page.locator('#lookup input').fill('https://x.com/i/status/2')
    page.locator('.go').click()
    wait_until(page, 'typeof window.release==="function"')
    page.locator('#clear').click()
    submit(page, '4', 0)
    expect(page.locator('#message')).to_contain_text(re.compile('too many|limit|later', re.I))
    page.evaluate('window.release()')
    page.wait_for_timeout(200)
    expect(page.locator('article')).to_have_count(0)
    expect(page.locator('#message')).to_contain_text(re.compile('too many|limit|later', re.I))
    print('  PASS failed stream, missing metadata, single quality, reset during lookup and throttling')


def digest(handle):
    return hashlib.file_digest(handle, 'sha256').hexdigest()


def download(page, card, variant, video, post):
    url = variant['url']
    selected(card, url)
    with page.expect_download() as event:
        card.locator('.save').click()
    download = event.value
    path = download.path()
    name = download.suggested_filename
    assert name.startswith('mediarip-') and post in name and name.lower().endswith('.mp4' if video else '.jpg'), name
    size = path.stat().st_size
    expect(card.locator('dd[data-bytes]')).to_have_attribute('data-bytes', str(size), timeout=12000)
    info = json.loads(subprocess.check_output([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
        'stream=width,height,codec_name:format=duration,size,format_name', '-of', 'json', str(path)]))
    assert size == int(info['format']['size'])
    stream = info['streams'][0]
    dimensions = [stream['width'], stream['height']]
    assert dimensions == [variant['width'], variant['height']], info
    expect(card.locator('dl')).to_contain_text(
        re.compile(rf'{dimensions[0]}\s*×\s*{dimensions[1]}\s*px'))
    fields = card.locator('dl').inner_text()
    if video:
        src, w, h, seconds = card.locator('video').evaluate(
            'v=>[v.currentSrc,v.videoWidth,v.videoHeight,v.duration]')
        assert [w, h] == dimensions
        assert 'mp4' in info['format']['format_name'] and 'MP4' in fields
        assert abs(seconds - float(info['format']['duration'])) < .15
        stamp = re.search(r'\b(\d+):(\d\d)\b', fields)
        assert stamp and int(stamp[1])*60+int(stamp[2]) == math.floor(seconds+.5), fields
        rate = re.search(r'(\d+(?:\.\d+)?)\s*Mb(?:ps|/s)', fields, re.I)
        assert rate and abs(float(rate[1]) - variant['bitrate']/1_000_000) <= .5 * 10**-len(rate[1].partition('.')[2]), fields
        response = page.request.get(src, headers={'Range': 'bytes=1024-2047'})
        assert response.status == 206
        assert response.headers['content-range'] == f'bytes 1024-2047/{size}'
        with path.open('rb') as file:
            file.seek(1024)
            assert response.body() == file.read(1024)
    else:
        assert stream['codec_name'] == 'mjpeg' and re.search(r'JPE?G', fields)
        assert card.locator('img').evaluate('i=>[i.naturalWidth,i.naturalHeight]') == dimensions
    print('    verified', name, dimensions, size, 'bytes')
    with path.open('rb') as file:
        return name, digest(file)


def live_case(page, width, post, types, shots):
    page.goto(BASE)
    with page.expect_response('**/resolve?*') as lookup:
        cards = submit(page, post, len(types))
    items = lookup.value.json()
    assert [i['type'] for i in items] == types, items
    chosen = {}
    for i, item in enumerate(items):
        card = cards.nth(i)
        options = item['variants']
        selected(card, options[0]['url'])
        video = item['type'] == 'video'
        if video:
            selector = card.locator('select')
            assert len(options) >= 2
            expect(selector.locator('option')).to_have_count(len(options))
            assert options[0]['bitrate'] == max(v['bitrate'] for v in options)
            previous = exercise(page, card.locator('video'))
        else:
            card.locator('img').evaluate('i=>i.decode()')
        name, checksum = download(page, card, options[0], video, post)
        if video:
            selector.select_option(index=1)
            selected(card, options[1]['url'])
            node = card.locator('video')
            wait_until(page, '''([i,t])=>{
                const v=document.querySelectorAll('article')[i].querySelector('video')
                return !v.seeking && Math.abs(v.currentTime-t)<.8
            }''', arg=[i, previous])
            exercise(page, node)
            name, checksum = download(page, card, options[1], True, post)
        chosen[name] = checksum
    layout(page)
    if len(types) > 1:
        assert len(chosen) == len(types)
        with page.expect_download() as event:
            page.locator('#download-all').click()
        bundle = event.value
        assert bundle.suggested_filename == f'mediarip-x-{post}.zip'
        with ZipFile(bundle.path()) as archive:
            assert len(archive.namelist()) == len(chosen)
            for name, checksum in chosen.items():
                with archive.open(name) as member:
                    assert digest(member) == checksum
        print('    ZIP member names and SHA-256 digests match current selections')
    if shots:
        page.screenshot(path=shots / f'{post}-{width}.png', full_page=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true', help='use public media against a running local app')
    parser.add_argument('--shots', type=Path, help='optional output directory for live screenshots')
    parser.add_argument('--port', type=int, default=3000)
    args = parser.parse_args()
    global BASE
    BASE = f'http://127.0.0.1:{args.port}'
    if args.shots:
        args.shots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=shutil.which('chromium'))
        cases = [(1280, '266031293945503744', ['image']),
                 (1280, '1585341984679469056', ['video']),
                 (375, '1349794411333394432', ['video']),
                 (320, '1577855540407197696', ['image', 'video'])]
        for width, post, types in (cases if args.live else [(1280, 'offline', [])]):
            print('Testing', post, width, flush=True)
            errors = []
            page = browser.new_page(viewport={'width': width, 'height': 820},
                                    is_mobile=width < 600, has_touch=width < 600,
                                    permissions=['clipboard-read', 'clipboard-write'],
                                    color_scheme='light')
            page.set_default_timeout(25000 if args.live else 8000)
            page.on('pageerror', lambda error: errors.append(str(error)))
            try:
                if args.live:
                    live_case(page, width, post, types, args.shots)
                else:
                    offline(page)
                assert not errors, errors
            except Exception:
                print('Browser errors:', errors)
                print(page.locator('body').inner_text()[:1100])
                raise
            finally:
                page.close()
            print('PASS', post, flush=True)
        browser.close()


if __name__ == '__main__':
    main()
