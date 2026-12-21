# MediaRip
> **Friends release on Render** — Start with [FRIENDS.md](FRIENDS.md). Use only friends.py for hosting.


> **Local invitation beta** — Follow [BETA.md](BETA.md) and run beta.py only. The rest of this file describes the separate development application.

Private, account-free X/Twitter media utility. Use only for media you have permission to retrieve. Public visibility does not establish consent, ownership or redistribution rights.

## Run

Use Python 3.11+ with system CA certificates. No runtime package installation or build step is required. From this directory run

```sh
POSTDROP_HOST=127.0.0.1 python3 server.py
```

Open http://127.0.0.1:3000/ in a modern browser. The Cloud preview runs the same entry point with its private port and outbound HTTPS proxy configured by the environment. Standard HTTPS_PROXY and NO_PROXY settings are respected. Never commit credentials. Stop the foreground process with Ctrl+C. Restart after Python changes.

## Inputs and permissions

- X or Twitter links such as https://x.com/example/status/123 and https://mobile.twitter.com/i/web/status/123/photo/2. Desktop, www, mobile and m hosts, status/statuses, i/status, share query strings, fragments and optional photo/video suffixes work. The whole post is considered. Only the ID is sent to the provider, even for an HTTP post URL.
- HTTPS t.co links get one HEAD to the fixed host. Only a single Location pointing straight to an HTTPS X/Twitter post is parsed. No general redirect following. If unsupported, paste the expanded post address.
- HTTPS pbs.twimg.com/media images are normalized to name=orig for JPEG, PNG, WebP or GIF. HTTPS video.twimg.com MP4 paths retain query parameters. Animated MP4s use the native player. No HLS, conversion, private session import, paywall handling or other platform integration.
- The adapter skips known restricted posts, media or variants. It cannot independently verify all permissions. Direct URLs lack post context. A selected version can become unavailable after lookup. Use another authorized version if appropriate.

## Architecture and endpoints

server.py accepts explicit routes, validates request envelopes, applies rate controls and uses JSON errors with error.code and error.message. core.py handles configuration, shared in-flight work, timeouts, safe error codes and origin cooldowns. x_adapter.py parses URLs, calls FxTwitter and returns media in source order. delivery.py owns headers, filenames, streaming and archives. index.html, app.js and styles.css implement the UI with native media elements.

| Request | Contract |
|---|---|
| GET /, /app.js, /styles.css, /mark.svg, /favicon.svg | Fixed assets |
| GET /resolve?url=… | Legacy array of best URLs on success |
| GET /resolve?details=1&url=… | Array of type, postId, original index, variants and flattened first variant |
| GET /metadata?url=… | Validated CDN HEAD, JSON format and bytes (nullable) |
| GET /stream?url=… | Inline MP4, single byte range or full response |
| GET /image?url=… | Inline image fallback for failed direct browser preview |
| GET /download?url=… | Original attachment, optional numeric post and index for naming |
| POST /bundle | Form URL-encoded items field containing a JSON array of {url,post,index}. Two to four files with one nonempty post ID and distinct indices. |

Percent-encode nested URLs. The former empty list and text errors now return structured errors. Variants carry url, width, height, duration in seconds and listed bitrate in bits/s. Unknown measurements stay null. When all dimensions are known, area then nominal bitrate determine order. Otherwise use listed bitrate. Dimensions come from X rendition paths or provider fields, then native measurements. Browser duration rounds to the nearest second, sizes are decimal and standard pixel tiers assume no specific scan mode. A nominal bitrate can differ from measured average. Browser requests at most three metadata calls simultaneously, once per distinct URL per lookup. It abandons header reads after 12 seconds and resolution after 35 seconds. A slow preview gets feedback after 15 seconds.

A future platform would need its own policy review, exact URL parser, provider, origin and redirect rules, normalization and tests. Keep the shared model and independent transfer validation. The browser, filename logic, CSP and media validation still refer to X hosts. Adding a host to an allowlist alone is insufficient.

## Resource settings

Set environment variables with the POSTDROP_ prefix before launch. Example POSTDROP_TRANSFERS=3. Positive integer values only except HOST. Bounds are checked in core.py and server.py.

| Suffix | Default | Scope |
|---|---:|---|
| HOST / PORT | 0.0.0.0 / 3000 | Bind address and TCP port. Use loopback on a personal machine. |
| URL_BYTES | 4096 | ASCII input URL. Encoded request target limit is 3 times this plus 256. |
| HEADER_KIB / BODY_KIB | 32 / 64 | Parsed request headers and ZIP form body |
| JSON_KIB | 1024 | Provider body before decoding |
| ITEMS / VARIANTS | 4 / 32 | Post item and per-video selection caps |
| FILE_MIB / BUNDLE_MIB | 512 / 256 | Per file including total ranged resource, aggregate uncompressed ZIP payload |
| WORKERS / TRANSFERS | 32 / 6 | HTTP workers and active media transfers including ZIP |
| LOOKUPS / PROBES | 4 / 8 | Concurrent provider or short-link calls and metadata HEADs |
| GLOBAL_RPM / CLIENT_RPM | 900 / 180 | API requests per sliding minute overall and per connecting IP |
| PROVIDER_RPM | 60 | Shared provider and short-link attempts per minute |
| BANDWIDTH_MIB | 2048 | Rolling 60-second media payload budget per process, counted before writing blocks |
| IO_SECONDS / LOOKUP_SECONDS | 15 / 8 | Socket operations and upstream lookup operations |
| TRANSFER_SECONDS | 600 | Total per transfer, checked between blocks and bundle files. A blocking operation can overrun by its timeout. |
| CACHE_SECONDS | 60 | Maximum reusable metadata age, only for public cacheable HEAD results, up to 128 entries |

Reads use 64 KiB blocks. Concurrent lookups coalesce. Provider JSON is not retained after completion. A lookup retries HTTP 502/503 once after 350 ms unless Retry-After applies. HTTP 429 or explicit backoff pauses that host. Limits are process-local and a reverse proxy may share one IP across users. Fixed safeguards include eight query fields, one range, no ZIP64 and a 15-minute cleanup timer for hidden download frames. Changing capacity requires reviewing the hosting budget and provider terms.

ZIP uses fresh HEADs and requires matching types and known lengths. It streams stored entries sequentially without media temp files. Selection identifiers are descriptive, not proof of post membership. If a member becomes unavailable or the budget expires after headers, the server closes the stream short of its promised length. Discard any incomplete file and retry individual items. Check browser download status for final completion. Unknown-length individual responses use chunked delivery. No resume guarantee for interrupted attachments.

## Tests

```sh
python3 -m unittest discover -v
python3 tests/browser.py
python3 tests/browser.py --live --port 3000 --shots ../scratch/screens
```

The standard-library tests use mocked upstreams and an ephemeral loopback HTTP listener. Browser tests require the Python playwright package, Chromium (system chromium or Playwright Chromium), ffmpeg with libx264 and ffprobe. Install separately in a test environment. Offline mode intercepts requests and generates images and short test clips. Live mode requires a running server, internet access and permission to retrieve the public fixtures. It downloads files temporarily and checks media, ranges and archive digests. Screenshots are optional. check.py is the older diagnostic smoke script and has weaker assertions. Live samples can disappear or change. Chromium emulation does not establish physical device support.

## Before public use

This is a private preview using Python's development HTTP server. Do not expose it directly. Evaluate platform terms, creator controls, provider authorization, privacy, attribution, licensing, complaint handling and commercial use. Add production TLS, managed worker and request deadlines, egress restrictions, durable shared quotas and monitoring. Confirm proxy range and streaming support. Do not assume CSP or rate limits provide authentication. Review service availability, CDN traffic costs and representative device compatibility.

No application account, permanent media history or URL access log. The interface is permanently dark. It ignores old postdrop-theme preferences and stores no new theme setting. The postdrop directory and POSTDROP_ configuration names remain for launch compatibility. MediaRip uses mediarip- download names, mark.svg for the standalone claw and favicon.svg for browser tabs. IP rate windows, URL keys and public metadata can reside temporarily in memory. X receives direct photo requests, FxTwitter receives post IDs, and t.co receives submitted short codes. Browser, host or proxy records may contain URLs. App warnings contain only controlled categories. Restrict access to infrastructure logs.
