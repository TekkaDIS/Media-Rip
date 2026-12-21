"""Offline end-to-end HTTP checks. Only upstream HTTP responses are simulated."""
import base64
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
import http.client
import io
import json
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
import zipfile

import core
from server import Handler, Server

# An actual 1px PNG and a multi-chunk transport fixture. Decoding and playback
# of real MP4s are checked separately in the live browser tests.
PNG = base64.b64decode(
    'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk'
    '+A8AAQUBAScY42YAAAAASUVORK5CYII='
)
VIDEO = b'\x00\x00\x00\x18ftypmp42' + bytes(range(256)) * 550
PHOTO = 'https://pbs.twimg.com/media/Example?format=png&name=orig'
MP4 = 'https://video.twimg.com/ext_tw_video/123/pu/vid/1280x720/Example.mp4?tag=7'
LOW = 'https://video.twimg.com/ext_tw_video/123/pu/vid/640x360/Small.mp4?tag=7'
POST = '123456789'
ITEMS = [{'post': POST, 'index': 1, 'url': PHOTO},
         {'post': POST, 'index': 2, 'url': LOW}]


class Response(io.BytesIO):
    """An upstream response with headers independent from the received body."""

    def __init__(self, data, kind, *, method='GET', status=200, span=None):
        super().__init__(b'' if method == 'HEAD' else data)
        self.status = status
        self.headers = Message()
        self.headers['Content-Type'] = kind
        self.headers['Content-Length'] = str(len(data))
        self.headers['Accept-Ranges'] = 'bytes'
        if span:
            self.headers['Content-Range'] = span


def upstream(url, *, method='GET', byte_range=None, timeout=None):
    if url == 'https://api.fxtwitter.com/i/status/' + POST:
        mixed = [
            {'url': PHOTO, 'type': 'photo', 'width': 1, 'height': 1},
            {'url': MP4, 'type': 'video', 'duration': 4.2, 'variants': [
                {'url': LOW, 'bitrate': 832000, 'content_type': 'video/mp4'},
                {'url': MP4, 'bitrate': 2176000, 'content_type': 'video/mp4'},
            ]},
        ]
        data = json.dumps({'tweet': {'media': {'all': mixed}}}).encode()
        return Response(data, 'application/json')
    if url == PHOTO:
        return Response(PNG, 'image/png', method=method)
    if url not in (MP4, LOW):
        raise AssertionError(f'Unexpected upstream URL {url}')
    data = VIDEO if url == MP4 else VIDEO[:90000]
    if not byte_range:
        return Response(data, 'video/mp4', method=method)
    first, last = byte_range.removeprefix('bytes=').split('-')
    start = int(first) if first else max(0, len(data) - int(last))
    end = min(int(last), len(data) - 1) if first and last else len(data) - 1
    if start > end:
        headers = Message()
        headers['Content-Range'] = f'bytes */{len(data)}'
        raise HTTPError(url, 416, 'Unsatisfiable', headers, io.BytesIO())
    return Response(data[start:end + 1], 'video/mp4', status=206,
                    span=f'bytes {start}-{end}/{len(data)}')


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = Server(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=cls.server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(worker.join, 5)
        cls.addClassCleanup(cls.server.shutdown)

    def setUp(self):
        self.remote = self.enterContext(patch('core.open_url', side_effect=upstream))

    def request(self, path, *, body=None, headers=None, **query):
        if query:
            path += '?' + urlencode(query)
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=5)
        try:
            conn.request('GET' if body is None else 'POST', path, body, headers or {})
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()

    def bundle(self, items=ITEMS):
        return self.request('/bundle', body=urlencode({'items': json.dumps(items)}),
                            headers={'Content-Type': 'application/x-www-form-urlencoded'})

    def assertProblem(self, reply):
        status, headers, body = reply
        self.assertGreaterEqual(status, 400)
        self.assertEqual(headers.get_content_type(), 'application/json')
        self.assertIsNone(headers.get('Content-Disposition'))
        problem = json.loads(body)['error']
        self.assertTrue(problem['code'])
        self.assertTrue(problem['message'])
        return problem['code']

    def test_homepage_security_and_static_assets(self):
        status, headers, body = self.request('/')
        self.assertEqual(status, 200)
        self.assertIn(b'MediaRip', body)
        for path in ('/favicon.svg', '/mark.svg'):
            code, mime, asset = self.request(path)
            self.assertEqual((code, mime.get_content_type()), (200, 'image/svg+xml'))
            self.assertIn(b'<path', asset)
        self.assertIn("script-src 'self'", headers['Content-Security-Policy'])
        self.assertEqual(headers['X-Content-Type-Options'], 'nosniff')
        self.assertEqual(self.request('/server.py')[0], 404)
        self.assertIn(b'/resolve', self.request('/app.js')[2])
        self.remote.assert_not_called()

    def test_mixed_post_legacy_and_detail_responses(self):
        url = f'https://mobile.twitter.com/example/status/{POST}?s=20&t=unused'
        self.assertEqual(json.loads(self.request('/resolve', url=url)[2]), [PHOTO, MP4])
        items = json.loads(self.request('/resolve', url=url, details=1)[2])
        self.assertEqual([i['index'] for i in items], [1, 2])
        self.assertEqual([i['type'] for i in items], ['image', 'video'])
        self.assertEqual([v['url'] for v in items[1]['variants']], [MP4, LOW])
        self.assertEqual(items[1]['bitrate'], 2176000)

    def test_metadata_never_gets_file_body(self):
        url = 'https://pbs.twimg.com/media/HeaderOnly?format=png&name=orig'
        self.remote.side_effect = lambda url, **kw: Response(PNG, 'image/png', method=kw['method'])
        data = json.loads(self.request('/metadata', url=url)[2])
        self.assertEqual((data['format'], data['bytes']), ('PNG', len(PNG)))
        self.assertEqual(self.remote.call_args.kwargs['method'], 'HEAD')

    def test_preview_and_attachment_integrity(self):
        status, headers, body = self.request('/image', url=PHOTO)
        self.assertEqual((status, headers.get_content_type(), body), (200, 'image/png', PNG))
        for item, data, kind, ext in zip(ITEMS, (PNG, VIDEO[:90000]),
                                         ('image/png', 'video/mp4'), ('.png', '.mp4')):
            with self.subTest(kind=kind):
                status, headers, body = self.request('/download', **item)
                self.assertEqual((status, headers.get_content_type(), body), (200, kind, data))
                self.assertEqual(int(headers['Content-Length']), len(data))
                self.assertEqual(headers.get_content_disposition(), 'attachment')
                name = headers.get_filename()
                self.assertIn(POST, name)
                self.assertTrue(name.endswith(ext))
                self.assertRegex(name, r'^[a-zA-Z0-9._-]+$')

    def test_byte_ranges_and_limits(self):
        for requested, first, stop in [('0-1', 0, 2), ('65998-66004', 65998, 66005),
                                       ('131072-', 131072, len(VIDEO)),
                                       ('-17', len(VIDEO)-17, len(VIDEO))]:
            with self.subTest(requested=requested):
                status, headers, body = self.request('/stream', url=MP4,
                                                     headers={'Range': 'bytes=' + requested})
                self.assertEqual((status, body), (206, VIDEO[first:stop]))
                self.assertEqual(headers['Accept-Ranges'], 'bytes')
                self.assertEqual(headers['Content-Range'], f'bytes {first}-{stop-1}/{len(VIDEO)}')
                self.assertEqual(int(headers['Content-Length']), len(body))
                self.assertEqual(headers.get_content_disposition(), 'inline')
        status, headers, _ = self.request('/stream', url=MP4, headers={'Range': 'bytes=9999999-'})
        self.assertEqual(status, 416)
        self.assertEqual(headers['Content-Range'], f'bytes */{len(VIDEO)}')
        self.remote.reset_mock()
        self.assertGreaterEqual(self.request('/stream', url=MP4,
                                             headers={'Range': 'bytes=0-3,5-6'})[0], 400)
        self.remote.assert_not_called()

    def test_untrusted_response_rejected_before_delivery(self):
        self.remote.side_effect = lambda *a, **kw: Response(b'fail', 'text/html')
        for path in ('/stream', '/download', '/image'):
            with self.subTest(path=path):
                self.assertProblem(self.request(path, url=PHOTO if path == '/image' else MP4))
        self.remote.side_effect = lambda *a, **kw: Response(b'ab', 'video/mp4', status=206,
                                                           span='bytes 0-9/10')
        self.assertProblem(self.request('/stream', url=MP4, headers={'Range': 'bytes=0-9'}))

    def test_all_media_routes_revalidate_before_network(self):
        for path in ('/resolve', '/stream', '/download', '/image', '/metadata'):
            with self.subTest(path=path):
                self.assertProblem(self.request(path, url='https://example.org/clip.mp4'))
        self.assertProblem(self.request('/image', url=MP4))
        self.assertProblem(self.request('/stream', url=PHOTO))
        self.assertProblem(self.bundle(items=[dict(ITEMS[0], url='https://example.org/a.jpg'),
                                              ITEMS[1]]))
        self.remote.assert_not_called()

    def test_zip_matches_individuals_and_selected_quality(self):
        status, headers, raw = self.bundle()
        self.assertEqual(status, 200)
        self.assertEqual(headers.get_content_type(), 'application/zip')
        self.assertEqual(int(headers['Content-Length']), len(raw))
        self.assertEqual(headers.get_content_disposition(), 'attachment')
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            self.assertEqual(len(z.infolist()), 2)
            self.assertIsNone(z.testzip())
            for item, member in zip(ITEMS, z.infolist()):
                self.assertEqual(member.compress_type, zipfile.ZIP_STORED)
                _, h, body = self.request('/download', **item)
                self.assertEqual(member.filename, h.get_filename())
                self.assertEqual(z.read(member), body)

    def test_preflight_caps_do_not_send_partial_zip(self):
        with patch.object(core, 'MAX_BUNDLE', len(PNG) + 89999):
            self.assertProblem(self.bundle())
        self.assertFalse(any(c.kwargs.get('method', 'GET') == 'GET'
                             for c in self.remote.call_args_list))
        self.assertProblem(self.bundle(items=ITEMS * 3))
        with patch.object(core, 'MAX_FILE', 1024):
            self.assertProblem(self.request('/download', url=MP4))

    def test_interruption_leaves_no_successful_download(self):
        def truncated(url, **kwargs):
            response = upstream(url, **kwargs)
            if url == LOW and kwargs.get('method', 'GET') == 'GET':
                response.truncate(100)
            return response

        self.remote.side_effect = truncated
        with self.assertRaises(http.client.IncompleteRead):
            self.request('/download', **ITEMS[1])
        with self.assertRaises(http.client.IncompleteRead):
            self.bundle()

    def test_parallel_transfers_keep_their_own_bytes(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            tasks = [pool.submit(self.request, '/download', url=u) for u in (PHOTO, MP4, LOW)]
            data = [t.result()[2] for t in tasks]
        self.assertEqual(data, [PNG, VIDEO, VIDEO[:90000]])

    def test_busy_and_rate_limited_requests_stop_before_network(self):
        with patch.object(core, 'transfers', threading.BoundedSemaphore(0)):
            result = self.request('/download', url=PHOTO)
            self.assertEqual(self.assertProblem(result), 'busy')
            self.assertEqual(result[0], 503)
            self.assertIn('Retry-After', result[1])
        with patch.object(core, 'clients', core.Window(1)):
            self.request('/resolve', url=PHOTO)
            result = self.request('/download', url=PHOTO)
            self.assertEqual(self.assertProblem(result), 'rate_limit')
            self.assertEqual(result[0], 429)
            self.assertIn('Retry-After', result[1])
        self.remote.assert_not_called()

    def test_provider_errors_do_not_leak_upstream_text(self):
        post = f'https://x.com/i/status/{POST}'
        for code, expected in ((403, 'restricted'), (404, 'unavailable'), (504, 'timeout')):
            with self.subTest(code=code):
                self.remote.side_effect = HTTPError(
                    post, code, 'private reason', Message(), io.BytesIO(b'private content'))
                reply = self.request('/resolve', url=post)
                self.assertEqual(self.assertProblem(reply), expected)
                self.assertNotIn(b'private', reply[2])
                self.assertNotIn(post.encode(), reply[2])
        self.remote.side_effect = lambda *args, **kwargs: Response(b'{oops', 'application/json')
        self.assertEqual(self.assertProblem(self.request('/resolve', url=post)), 'provider')
