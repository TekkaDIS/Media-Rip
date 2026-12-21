# MediaRip private release • Owner panel

Use Python 3.12, system CA certificates, Render Free and a dedicated Neon Free database. Keep GitHub private, automatic deployment off and both accounts free of payment methods. Use only friends.py behind Render HTTPS. server.py has no authentication and beta.py serves loopback samples only.

## First release from Friends V1.1

1. Preserve the deployed commit and confirm who owns the existing generated 43-character owner credential out of band. Never use invitation order. If unsure, provision a new random 32-byte base64url token without padding in a secure password manager. Use only a high-entropy token for this special credential.
2. In the dedicated database run schema.sql once as the database owner. Give the application a separate read/write role limited to that database's public tables. No schema creation, no administrative membership. Use the direct connection URL with this role. Never put it in source or browser code.
3. Configure Render's private environment. MR_DATABASE_URL is the PostgreSQL URL. MR_OWNER_SHA256 is the lowercase SHA-256 hex digest of the owner token without a newline. MR_LOOKUP_KEY is an independent 32-byte random secret encoded as 64 lowercase hex characters. Preserve this key in a secure backup. Loss requires resetting invitations. A mismatch blocks startup. Owner verifier changes end the previous owner session on startup. Drain the old instance first when rotating.
4. Preserve MR_INVITES for the initial import only. The first transaction excludes the explicit owner digest, deduplicates existing verifier values and assigns generic names and import timestamps. Original names and creation dates are unavailable. The migration marker prevents replay on subsequent startups. Check counts privately and then retire MR_INVITES. Old sessions must sign in again. Legacy random friend tokens upgrade to Argon2id on first login. Never re-import stale lists after deleting an invitation.
5. MR_POST_IDS was the V1.1 post list. The hosted application now ignores it. No post-specific configuration or approval is required. An existing value can remain for rollback. Use only public posts and media you are permitted to access and download. Provider signals can be incomplete. Public availability alone does not establish permission.
6. Build with **python -m pip install -r requirements.txt**, start with **python friends.py**. Keep TCP health checks, Free and manual deploys. render.yaml documents the intended settings. Editing it alone does not reconfigure an existing manually created service. Deploy only after approval. Confirm HTTPS, login, owner and friend routes, rejection of admin requests, media playback, download integrity and logout on the real host.

## Managing access from a phone or computer

Sign in with the owner password. Use **Create invitation**, enter a nickname, choose an optional last valid UTC date and status, then generate and copy a password or enter and confirm your own. Use a unique password manager value. Copy before saving and share privately only after success. Clear the clipboard. The server cannot return the password. Avoid names containing sensitive information.

Use **Sessions → Refresh** to see unexpired logins. An active session does not prove someone is online. End session signs a friend out once. Disable also blocks future login until enabled. Reset or Remove requires your owner password, ends the friend's session, and changes or deletes the credential. An expired invitation must be replaced. In-flight transfers, existing downloads and external links cannot be recalled. Use **MediaRip** to download and **Owner panel** to return. Always sign out on shared devices.

## Security and recovery

GET /admin and its scripts/styles require the owner. GET /admin/invitations returns only display records and revision numbers. POST at the same path accepts exact JSON payloads with the same Origin and X-MediaRip-Admin header. Never enable cross-origin access. Database transactions serialize changes and reject stale revisions. Secure HttpOnly SameSite=Strict cookies carry signed randomness. PostgreSQL stores only session fingerprints. One session per account, one reserved owner slot. Friend secrets use salted Argon2id (32 MiB, 3 passes, one lane) and a separately keyed HMAC lookup. If the key and database both leak, fast guessing becomes possible. Rotate affected credentials in an incident. The database contains nicknames, dates and login times. Audit logs omit these, request bodies and secrets. Provider backups have separate retention.

A database outage fails closed. Check service status, quotas and configuration without printing environment values. Use Render Suspend to stop service during an incident. Never automatically revert to V1.1 with the old invitation list. Reverting could restore revoked passwords. Prefer a tested compatible release with the same schema and key or keep the app suspended until fixed.

## Operations

Monitor service Metrics, workspace Billing and aggregate reserved-byte logs. Hobby includes 5 GB outbound and 750 free instance hours per workspace per month. Free web services sleep after 15 idle minutes. Render documents suspension on bandwidth exhaustion without a payment method and can suspend excessive service-initiated traffic earlier. Build exhaustion can disable new builds. Do not upgrade. Disable the service via its dashboard Suspend action and confirm it stops responding. On resuming, recheck billing and authentication. Check current terms before every release.

POSTDROP_ settings are positive integers. Defaults in friends.py are WORKERS 12, TRANSFERS 2, FILE_MIB 24, BUNDLE_MIB 32, BANDWIDTH_MIB 48 per rolling minute, GLOBAL_RPM 180, IO_SECONDS 8, TRANSFER_SECONDS 90, LOOKUPS 1, PROBES 2 and PROVIDER_RPM 8. Gate defaults are DAILY_MIB 96 per UTC day, LOGIN_RPM 10 across the service, SESSION_RPM 60 per invitation, SESSIONS 8 and SESSION_MINUTES 240. Up to 32 invitations. Up to four items per post. The gate reserves response bytes before streaming, including byte ranges, image previews and ZIPs. No refund on interruption. Unknown transfer sizes are rejected. Counters are per process and reset on sleep, restart or deploy. They exclude non-media traffic. They are not a financial guarantee.

Signed-in owners and friends can submit full public X/Twitter status links via POST /resolve. The server parses only a numeric ID and contacts a fixed FxTwitter endpoint. Explicit access and download denials are honored before issuing file references. Short and direct links are disabled for this release. Provider lookups send the ID to FxTwitter. Original links point at X CDN hosts. Temporary session-bound references to server-selected variants expire in 15 minutes or earlier under load. Resubmit the post to refresh. No media storage or full-file buffering. Service operators may retain request metadata. Do not use sensitive posts.

Database limits per process include 6 simultaneous connections, 8 seconds to connect, 6 seconds per statement, two parallel hashes, 40 owner API calls and 5 owner password confirmations per minute. Watch the Neon project usage page and Render billing metrics. Free capacity varies by provider and is shared with other workloads. Never enable paid overage. Neon sleep retains records. Quota suspension can interrupt access.

## Release checks

Install OpenSSL, FFmpeg, Chromium and Python dependencies in an isolated environment. Keep disposable test databases separate from hosting.

    python -m pip install -r requirements-dev.txt
    python samples.py
    python -m unittest discover
    python tests/browser.py
    python -m tests.beta_browser
    python -m tests.friends_browser
    python -m tests.friends_browser test-results/managed --managed
    python -m tests.admin_browser test-results/owner

Require database tests to run without skips. These browser suites use local TLS or offline fixtures. Keep changes in a separate branch, tag a passing checkpoint and obtain owner approval before advancing the private release branch and manually deploying the verified revision. Repeat external checks and remove temporary test invitations.
