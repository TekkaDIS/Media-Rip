"""X post lookup and normalization. Only this module interprets provider fields."""

import re
from urllib.parse import parse_qs, urlsplit

from core import AppError, MAX_ITEMS, MAX_URL, MAX_VARIANTS, expand_short, provider_json

_POST_HOST = re.compile(r"(?:(?:www|mobile|m)\.)?(?:twitter|x)\.com")
_POST_PATH = re.compile(
    r"/(?:[A-Za-z0-9_]+|i/web)/status(?:es)?/([0-9]{1,22})(?:/(?:photo|video)/[0-9]+)?/?"
)
_IMAGE = "pbs.twimg.com"
_VIDEO = "video.twimg.com"
_IMAGE_PATH = re.compile(
    r"/media/([A-Za-z0-9_-]+)(?:\.([A-Za-z]+))?(?::[A-Za-z0-9_]+)?"
)
_VIDEO_PATH = re.compile(r"/(?:[A-Za-z0-9_-][A-Za-z0-9_.-]*/)*[A-Za-z0-9_-][A-Za-z0-9_.-]*\.mp4")
_RESOLUTION = re.compile(r"/vid/(?:avc1/)?([1-9][0-9]{0,4})x([1-9][0-9]{0,4})/")
_ANIMATIONS = {"gif", "animated", "animated_gif"}


def _parse(url):
    if (not isinstance(url, str) or len(url) > MAX_URL or not url.isascii()
            or re.search(r"[\x00-\x20\x7f\\]", url)):
        raise AppError("invalid_url")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise AppError("invalid_url") from None
    # Match the whole authority. Credentials, extra ports and IP literals never qualify.
    if parts.scheme not in {"https", "http"} or not re.fullmatch(r"[A-Za-z0-9.-]+", parts.netloc):
        raise AppError("invalid_url")
    return parts._replace(netloc=parts.netloc.lower(), fragment="")


def media(url):
    """Validate independently for every CDN operation. Reconstruct only approved URLs."""
    parts = _parse(url)
    if parts.scheme != "https" or parts.netloc not in {_IMAGE, _VIDEO}:
        raise AppError("invalid_url")
    if parts.netloc == _IMAGE:
        match = _IMAGE_PATH.fullmatch(parts.path)
        if not match:
            raise AppError("unsupported")
        fmt = (match[2] or parse_qs(parts.query).get("format", ["jpg"])[0]).lower()
        if fmt not in {"jpg", "jpeg", "png", "webp", "gif"}:
            raise AppError("unsupported")
        original = f"https://{_IMAGE}/media/{match[1]}?format={fmt}&name=orig"
        if len(original) > MAX_URL:
            raise AppError("invalid_url")
        return original
    if not _VIDEO_PATH.fullmatch(parts.path):
        raise AppError("unsupported")
    return parts.geturl()


def media_type(url):
    return "video" if urlsplit(media(url)).netloc == _VIDEO else "image"


def _post_id(parts):
    if parts.netloc == "t.co":
        if parts.scheme != "https" or not re.fullmatch(r"/[A-Za-z0-9]{1,64}/?", parts.path):
            raise AppError("unsupported")
        # HEAD a fixed short-link origin. Ignore tracking parameters and never GET Location.
        parts = _parse(expand_short("https://t.co" + parts.path.rstrip("/")))
        if parts.scheme != "https":
            raise AppError("unsupported")
    match = _POST_PATH.fullmatch(parts.path)
    if not _POST_HOST.fullmatch(parts.netloc) or not match:
        raise AppError("unsupported")
    return match[1]


def _restricted(record, *, nested=False):
    """Honor explicit denials. Missing permission data cannot establish creator consent."""
    if not isinstance(record, dict):
        return False
    for key, value in record.items():
        name = key.replace("_", "").lower()
        if not nested and name in {"allowdownloadstatus", "permissions", "downloadpermissions"}:
            if _restricted(value, nested=True):
                return True
        if isinstance(value, str):
            value = value.strip().lower()
        if name in {"visibility", "audience"} and value in ("private", "protected", "followers", "restricted"):
            return True
        if name in {"protected", "iswithheld", "isdownloadrestricted", "isdownloadblocked", "private", "restricted", "isprotected", "withheld",
                    "isprivate", "isrestricted", "downloadsdisabled", "isdownloaddisabled",
                    "downloadrestricted", "downloadblocked", "downloaddisabled", "nodownload"}:
            if value in (True, "true", "1"):
                return True
        if name in {"allowdownloadstatus", "downloadpermission", "downloadable", "isdownloadable", "candownload", "allowdownload",
                    "allowdownloads", "downloadallowed", "downloadenabled", "downloadsallowed",
                    "isdownloadenabled", "isdownloadallowed", "downloadsenabled"}:
            if value in (False, "false", "0", "disabled", "denied", "blocked", "not_allowed"):
                return True
    return False


def _positive(value):
    return value if type(value) is int and 0 < value < 2**53 else None


def _variant(url, source, video):
    width, height = _positive(source.get("width")), _positive(source.get("height"))
    duration = source.get("duration")
    if type(duration) not in (int, float) or not 0 < duration < 2**53:
        duration = None
    if video:
        # X rendition paths explicitly encode pixel dimensions. Browser metadata takes priority.
        match = _RESOLUTION.search(urlsplit(url).path)
        if match:
            width, height = map(int, match.groups())
    return {
        "url": url,
        "width": width, "height": height,
        "duration": duration if video else None,
        "bitrate": _positive(source.get("bitrate")) if video else None,
    }


def _candidates(item):
    for key in ("variants", "formats"):
        values = item.get(key)
        if isinstance(values, list):
            yield from (entry for entry in values if isinstance(entry, dict))
    yield item


def _variants(item):
    """Merge duplicate renditions and ensure a default URL cannot undo a denied variant."""
    kind = item.get("type")
    if not isinstance(kind, str):
        kind = ""
    video = kind in _ANIMATIONS or kind == "video"
    blocked = set()
    available = {}
    for candidate in _candidates(item):
        try:
            url = media(candidate.get("url"))
        except AppError:
            continue
        path = url.partition("?")[0]
        if _restricted(candidate):
            blocked.add(path)
            available.pop(path, None)
            continue
        if path in blocked:
            continue
        is_video = urlsplit(url).netloc == _VIDEO
        if (video and not is_video) or (kind in {"photo", "image"} and is_video):
            continue
        variant = _variant(url, candidate, is_video)
        if path not in available:
            available[path] = variant
        else:
            existing = available[path]
            for key, value in variant.items():
                if existing[key] is None:
                    existing[key] = value

    if not available and blocked:
        raise AppError("restricted")
    variants = list(available.values())
    if not variants:
        return []
    # Do not mix a fallback poster image into the selectable video qualities.
    videos = [v for v in variants if urlsplit(v["url"]).netloc == _VIDEO]
    if not videos:
        return variants[:1]
    dimensions_known = all(v["width"] and v["height"] for v in videos)
    videos.sort(key=lambda v: (
        v["width"] * v["height"] if dimensions_known else 0, v["bitrate"] or 0
    ), reverse=True)
    return videos[:MAX_VARIANTS]


def _result(variants, post_id, index, animated=False):
    best = variants[0]
    kind = media_type(best["url"])
    if animated and kind == "video":
        kind = "animated"
    return {"postId": post_id, "index": index, "type": kind, "variants": variants, **best}


def _post_media(data, post_id):
    if not isinstance(data, dict):
        raise AppError("provider")
    code = str(data.get("code", 200))
    if code != "200":
        errors = {
            "401": "restricted", "403": "restricted", "451": "restricted",
            "404": "unavailable", "410": "unavailable", "429": "rate_limit",
            "408": "timeout", "504": "timeout",
        }
        raise AppError(errors.get(code, "provider"))
    tweet = data.get("tweet")
    if not isinstance(tweet, dict) or not tweet:
        raise AppError("provider")
    if str(tweet.get("id", post_id)) != post_id:
        raise AppError("provider")
    if tweet.get("deleted") is True:
        raise AppError("unavailable")
    bundle = tweet.get("media")
    if any(_restricted(r) for r in (data, tweet, tweet.get("author"), bundle)):
        raise AppError("restricted")
    if bundle is None:
        return []
    if not isinstance(bundle, dict):
        raise AppError("provider")
    items = bundle.get("all", [])
    if not isinstance(items, list):
        raise AppError("provider")
    return items


def resolve(url, *, posts_only=False):
    """Return original post order, original 1-based indices and best-first choices."""
    parts = _parse(url)
    # Hosted lookups accept only status links. Never resolve redirects or relay pasted CDN URLs.
    if posts_only and not _POST_HOST.fullmatch(parts.netloc):
        raise AppError("unsupported")
    if parts.netloc in {_IMAGE, _VIDEO}:
        direct = media(url)
        # A pasted URL alone is not trusted as proof of dimensions or duration.
        variant = _variant(direct, {}, False)
        return [_result([variant], None, 1)]

    post_id = _post_id(parts)
    data = provider_json("https://api.fxtwitter.com/i/status/" + post_id)
    items = _post_media(data, post_id)
    results = []
    denied = False
    for index, item in enumerate(items[:MAX_ITEMS], 1):
        if not isinstance(item, dict):
            continue
        if _restricted(item):
            denied = True
            continue
        try:
            variants = _variants(item)
        except AppError as error:
            if error.code != "restricted":
                raise
            denied = True
            continue
        if variants:
            results.append(_result(variants, post_id, index, str(item.get("type")) in _ANIMATIONS))
    if not results:
        raise AppError("restricted" if denied else "no_media")
    return results
