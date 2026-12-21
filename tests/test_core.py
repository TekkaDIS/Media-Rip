import io
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError

import core
import delivery
from tests.test_http import Response

API = 'https://api.fxtwitter.com/i/status/246'
CLIP = 'https://video.twimg.com/test.mp4'


def error(status, delay=None):
    headers = Message()
    if delay:
        headers['Retry-After'] = delay
    return HTTPError(API, status, 'upstream', headers, io.BytesIO())


class CoreChecks(unittest.TestCase):
    def test_retry_once(self):
        replies = [error(503), Response(b'{"tweet":{}}', 'application/json')]
        with patch('core.open_url', side_effect=replies) as call:
            self.assertEqual(core.provider_json(API), {'tweet': {}})
            self.assertEqual(call.call_count, 2)
        with patch('core.open_url', side_effect=[error(502),error(502)]) as call:
            with self.assertRaisesRegex(core.AppError, 'provider'):
                core.provider_json(API)
            self.assertEqual(call.call_count, 2)

    def test_cooldown(self):
        with patch('core._cooldowns', {}), patch('core.open_url', side_effect=error(429, '20')) as call:
            for _ in range(2):
                with self.assertRaisesRegex(core.AppError, 'rate_limit'):
                    core.provider_json(API)
            call.assert_called_once()

    def test_timeout_and_body_cap(self):
        with patch('core.open_url', side_effect=TimeoutError):
            with self.assertRaisesRegex(core.AppError, 'timeout'):
                core.provider_json(API)
        with patch('core.MAX_PROVIDER', 4):
            reply = Response(b'{"number":3}', 'application/json')
            del reply.headers['Content-Length']
            with self.assertRaisesRegex(core.AppError, 'provider'):
                core.read_json(reply)
            self.assertEqual(reply.tell(), 5)

    def test_shared_inflight(self):
        shared = core.SharedLookups()
        ready = threading.Event()
        release = threading.Event()

        def slow():
            ready.set()
            release.wait(2)
            return 'value', 0

        with ThreadPoolExecutor(2) as pool:
            leader = pool.submit(shared.get, 'key', slow)
            self.assertTrue(ready.wait(2))
            future = shared.pending['key']
            wait = future.result

            def join(timeout):
                release.set()
                return wait(timeout)

            with patch.object(future, 'result', side_effect=join):
                self.assertEqual(shared.get('key', self.fail), 'value')
            self.assertEqual(leader.result(), 'value')

    def test_cache_policy(self):
        for directive, expected in [('public, max-age=60', 1), ('no-store', 2)]:
            def head(*args, **kwargs):
                r = Response(b'abc', 'video/mp4', method='HEAD')
                r.headers['Cache-Control'] = directive
                return r
            with patch('core.shared', core.SharedLookups()), patch('core.open_url', side_effect=head) as call:
                for _ in range(2):
                    self.assertEqual(delivery.inspect_file(CLIP), ('video/mp4', 3))
                self.assertEqual(call.call_count, expected)

    def test_budget_and_deadline(self):
        with patch('core.time.monotonic', return_value=1) as clock:
            budget = core.ByteBudget(100)
            budget.check(99)
            with self.assertRaisesRegex(core.AppError, 'rate_limit'):
                budget.check(2)
            clock.return_value = 62
            budget.check(100)
            with self.assertRaisesRegex(core.AppError, 'timeout'):
                list(delivery.chunks(io.BytesIO(b'abc'), 3, 61))
