"""No-network X parsing, provider normalization and access-policy checks."""

import unittest
from unittest.mock import patch

from core import AppError, MAX_URL
from x_adapter import media, media_type, resolve


POST = "https://x.com/user/status/1234"
PHOTO = "https://pbs.twimg.com/media/ABC_1.jpg"
SMALL = "https://video.twimg.com/ext_tw_video/42/pu/vid/avc1/640x360/a.mp4?tag=1"
LARGE = "https://video.twimg.com/ext_tw_video/42/pu/vid/1920x1080/b.mp4"


def response(*items):
    return {"code": 200, "tweet": {"id": "1234", "media": {"all": list(items)}}}


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.provider = self.enterContext(patch("x_adapter.provider_json"))
        self.short = self.enterContext(patch("x_adapter.expand_short"))
        self.provider.return_value = response({"type": "photo", "url": PHOTO})

    def assert_error(self, code, function, *args):
        with self.assertRaises(AppError) as error:
            function(*args)
        self.assertEqual(error.exception.code, code)

    def test_domains_paths_and_tracking(self):
        for url in [
            POST, "http://twitter.com/Some_user/statuses/1234",
            "https://m.twitter.com/i/web/status/1234?ref=abc",
            "https://mobile.x.com/user/status/1234/photo/1/?s=20&t=a",
            "https://www.X.COM/i/status/1234/video/2#abc",
        ]:
            with self.subTest(url=url):
                self.assertEqual(resolve(url)[0]["postId"], "1234")
                self.provider.assert_called_with("https://api.fxtwitter.com/i/status/1234")
        self.short.assert_not_called()

    def test_direct_links(self):
        self.assertEqual(media(PHOTO + ":small"), "https://pbs.twimg.com/media/ABC_1?format=jpg&name=orig")
        self.assertEqual(media("https://pbs.twimg.com/media/a?name=large&format=png"),
                         "https://pbs.twimg.com/media/a?format=png&name=orig")
        self.assertEqual(media_type(PHOTO), "image")
        self.assertEqual(media_type(SMALL), "video")
        self.assertEqual(media(SMALL + "#abc"), SMALL)
        item = resolve(SMALL)[0]
        self.assertIsNone(item["postId"])
        self.assertIsNone(item["width"])
        self.assertEqual(len(item["variants"]), 1)
        self.assertEqual(resolve(PHOTO)[0]["url"], media(PHOTO))
        self.provider.assert_not_called()

    def test_local_validation(self):
        for bad in [
            "https://x.com.evil.invalid/user/status/1234",
            "https://user@x.com/user/status/1234",
            "https://x.com:443/user/status/1234",
            "https://x.com/user/status/abc", "https://x.com/user",
            "https://x.com/user/status/" + "9"*23, "https://example.com/",
            "http://t.co/abc", "https://t.co/post/1234", "https://t.co/abc%20",
            "http://pbs.twimg.com/media/a.jpg",
            "https://pbs.twimg.com/media/a.svg", "https://pbs.twimg.com/profile/a.jpg",
            "https://video.twimg.com/vid/../a.mp4", "https://video.twimg.com/vid/%2e%2e/a.mp4",
            "https://video.twimg.com/vid/a.m3u8", "https://video.twimg.com.evil.invalid/a.mp4",
            "https://video.twimg.com:80/a.mp4", "https://video.twimg.com/foo\\a.mp4",
            LARGE + "\r\n", "file:///sample", "text", "https://[", "x" * (MAX_URL + 1), None,
        ]:
            with self.subTest(value=bad):
                with self.assertRaises(AppError):
                    resolve(bad)
                with self.assertRaises(AppError):
                    media(bad)
        self.provider.assert_not_called()
        self.short.assert_not_called()

    def test_short_link_single_hop(self):
        self.short.return_value = POST + "?s=20"
        self.assertEqual(resolve("https://t.co/AbC02?tracking=1")[0]["postId"], "1234")
        self.short.assert_called_once_with("https://t.co/AbC02")
        for target in [SMALL, "https://t.co/abc", "https://example.com/abc", "http://x.com/i/status/1"]:
            self.short.reset_mock()
            self.short.return_value = target
            self.assert_error("unsupported", resolve, "https://t.co/AbC02")
            self.short.assert_called_once()
        self.provider.assert_called_once()

    def test_mixed_animation_and_multiple_photos(self):
        self.provider.return_value = response(
            {"type": "photo", "url": PHOTO, "width": 300, "height": 200},
            {"type": "gif", "url": SMALL, "duration": 2.7},
            {"type": "photo", "url": "https://pbs.twimg.com/media/foo.png"},
        )
        results = resolve(POST)
        self.assertEqual([v["type"] for v in results], ["image", "animated", "image"])
        self.assertEqual([v["index"] for v in results], [1, 2, 3])
        self.assertEqual(results[0]["width"], 300)
        self.assertEqual(results[1]["duration"], 2.7)
        self.assertEqual(results[1]["url"], SMALL)
        self.assertEqual(results[2]["url"], "https://pbs.twimg.com/media/foo?format=png&name=orig")

    def test_all_mp4_variants_sorted_and_deduplicated(self):
        self.provider.return_value = response({
            "type": "video", "url": SMALL, "duration": 9,
            "variants": [{"url": SMALL, "bitrate": 128000}, {"url": LARGE},
                         {"url": "https://video.twimg.com/master.m3u8"}, None],
            "formats": [{"url": LARGE, "bitrate": 2400000}, {"url": PHOTO}],
        })
        item = resolve(POST)[0]
        self.assertEqual(item["url"], LARGE)
        self.assertEqual(item["width"], 1920)
        self.assertEqual(item["bitrate"], 2400000)
        self.assertEqual([v["height"] for v in item["variants"]], [1080, 360])
        self.assertEqual(item["variants"][1]["duration"], 9)
        self.assertIsNone(item["duration"])

    def test_missing_and_bad_metadata(self):
        self.provider.return_value = response(
            None, {"url": False}, {"url": "https://video.twimg.com/a.mp4", "width": True,
                                  "height": -123, "duration": float("nan"), "bitrate": "1000"})
        item = resolve(POST)[0]
        self.assertEqual(item["index"], 3)
        for key in ("width", "height", "duration", "bitrate"):
            self.assertIsNone(item[key])

    def test_restrictions(self):
        for extra in [{"author": {"protected": True}}, {"download_allowed": False},
                      {"allow_download_status": {"allow_download": False}},
                      {"canDownload": False}, {"is_download_enabled": False}]:
            data = response({"url": PHOTO})
            data["tweet"].update(extra)
            self.provider.return_value = data
            self.assert_error("restricted", resolve, POST)
        self.provider.return_value = response({"url": LARGE, "downloadable": False})
        self.assert_error("restricted", resolve, POST)

    def test_denied_variant_cannot_return_as_default_or_duplicate(self):
        item = {"url": LARGE, "variants": [{"url": LARGE, "can_download": False}],
                "formats": [{"url": LARGE + "?tag=2"}]}
        self.provider.return_value = response(item)
        self.assert_error("restricted", resolve, POST)
        item["formats"].append({"url": SMALL})
        self.provider.return_value = response({"url": PHOTO, "protected": True}, item)
        only = resolve(POST)
        self.assertEqual([(v["index"], v["url"]) for v in only], [(2, SMALL)])
        self.assertEqual(len(only[0]["variants"]), 1)

    def test_provider_errors_and_unsupported_media(self):
        for code, reason in [(403, "restricted"), (404, "unavailable"), (429, "rate_limit"),
                             (504, "timeout"), (500, "provider")]:
            self.provider.return_value = {"code": code}
            self.assert_error(reason, resolve, POST)
        for malformed in [None, [], {}, {"tweet": {"id": "9999"}},
                          {"tweet": {"media": {"all": 123}}}]:
            self.provider.return_value = malformed
            self.assert_error("provider", resolve, POST)
        self.provider.return_value = response({"type": "video", "url": PHOTO})
        self.assert_error("no_media", resolve, POST)
        self.provider.return_value = response()
        self.assert_error("no_media", resolve, POST)
