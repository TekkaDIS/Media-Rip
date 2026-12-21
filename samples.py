"""Fixed, locally generated beta media. No remote URL or user-derived filesystem path."""
import subprocess
import time
import zipfile
from pathlib import Path

import core
import delivery

ROOT = Path(__file__).resolve().parent / 'samples'
PHOTO = 'mediarip-pattern.png'
VIDEOS = ('mediarip-640x360.mp4', 'mediarip-320x180.mp4')
FILES = (PHOTO, *VIDEOS)


def build():
    ROOT.mkdir(exist_ok=True)
    for name in FILES:
        args = (['-i', 'smptebars=size=640x360', '-frames:v', '1'] if name == PHOTO else
                ['-i', 'testsrc2=size=' + name[9:-4] + ':rate=24', '-t', '8',
                 '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-movflags', '+faststart'])
        subprocess.run(['ffmpeg', '-loglevel', 'error', '-y', '-f', 'lavfi', *args,
                        '-threads', '1', str(ROOT / name)], check=True)
    for name in VIDEOS:
        with zipfile.ZipFile(ROOT / (name + '.zip'), 'w') as archive:
            for entry in (PHOTO, name):
                archive.write(ROOT / entry, entry)


def send(handler, name, gate, attachment=False):
    path = ROOT / name
    size = path.stat().st_size
    if size > (core.MAX_BUNDLE if name.endswith('.zip') else core.MAX_FILE):
        raise core.AppError('size')
    kind = {'.png': 'image/png', '.mp4': 'video/mp4', '.zip': 'application/zip'}[path.suffix]
    headers = {'Accept-Ranges': 'bytes'}
    if attachment:
        filename = 'mediarip-samples.zip' if name.endswith('.zip') else name
        headers['Content-Disposition'] = f'attachment; filename="{filename}"'
    start, end = 0, size - 1
    ranges = handler.headers.get_all('Range', [])
    if ranges:
        if len(ranges) != 1 or not ranges[0]:
            raise core.AppError('range')
        delivery.check_range(ranges[0])
        left, right = ranges[0][6:].split('-')
        start = int(left) if left else max(0, size-int(right))
        if left and right:
            end = min(end, int(right))
        if start > end:
            raise core.AppError('range', headers={'Content-Range': f'bytes */{size}'})
        headers['Content-Range'] = f'bytes {start}-{end}/{size}'
    length = end - start + 1
    with core.slot(core.transfers), path.open('rb') as source:
        source.seek(start)
        core.bandwidth.check(length)
        gate.reserve(length)
        handler.begin(206 if ranges else 200, kind, length, headers)
        deadline = time.monotonic() + core.TRANSFER_TIME
        while length:
            handler.connection.settimeout(delivery.remaining(deadline))
            block = source.read(min(core.CHUNK, length))
            if not block:
                raise core.AppError('download')
            handler.wfile.write(block)
            length -= len(block)


def serve(handler, req, query, gate):
    base = gate.origin + '/sample/'
    allowed = {base + name: name for name in FILES}
    if req.path == '/bundle' and handler.command == 'POST':
        items = handler.read_bundle()
        for name in VIDEOS:
            if items == [{'url': base + PHOTO, 'post': '1', 'index': 1},
                         {'url': base + name, 'post': '1', 'index': 2}]:
                if any((ROOT / f).stat().st_size > core.MAX_FILE for f in (PHOTO, name)):
                    raise core.AppError('size')
                return send(handler, name + '.zip', gate, True)
        raise core.AppError('samples')
    if handler.command != 'GET':
        raise core.AppError('method')
    url = query.get('url', '')
    if req.path == '/resolve':
        if url != 'samples':
            raise core.AppError('samples')
        image = dict(url=base + PHOTO, width=640, height=360)
        variants = [dict(url=base + name, width=w, height=h, duration=8)
                    for name, (w,h) in zip(VIDEOS, [(640,360), (320,180)])]
        return handler.reply([dict(type='image', index=1, postId='1', variants=[image], **image),
                              dict(type='video', index=2, postId='1', variants=variants, **variants[0])])
    if gate.origin + req.path in allowed:
        return send(handler, allowed[gate.origin + req.path], gate)
    if url not in allowed:
        raise core.AppError('samples')
    name = allowed[url]
    if req.path == '/metadata':
        return handler.reply({'format': 'PNG' if name == PHOTO else 'MP4',
                              'bytes': (ROOT / name).stat().st_size})
    if (req.path == '/download' or req.path == ('/image' if name == PHOTO else '/stream')):
        return send(handler, name, gate, req.path == '/download')
    raise core.AppError('missing')


if __name__ == '__main__':
    build()
