# MediaRip private beta • local release

This build runs on **127.0.0.1 only**. It contains a generated PNG and two MP4 choices after local setup. It cannot resolve external media. The regular server.py entry point is unauthenticated development software. Never publish it or tunnel it to other users. No provider account, payment instrument, domain, database, tracking service or email delivery is required.

## Local start on a trusted computer

Use a private working directory on Linux or macOS. Requirements are Python 3.11+, OpenSSL with -addext, and FFmpeg with libx264. No Python packages are needed to run the application. From the release root run the following Bash commands once. Use a new private directory for each independent installation. The example's self-signed certificate is for loopback testing only. For browser use prefer a locally trusted development certificate for IP 127.0.0.1. Do not distribute the key or disable browser certificate checks globally.

```bash
umask 077
export MR_DIR="$HOME/.mediarip-local"
mkdir -m 700 "$MR_DIR" || exit 1
openssl req -x509 -newkey rsa:2048 -nodes -days 7 -subj /CN=localhost \
  -addext subjectAltName=IP:127.0.0.1 -keyout "$MR_DIR/server.key" -out "$MR_DIR/server.pem"
python3 invite.py "$MR_DIR/owner.invite" > "$MR_DIR/verifiers"
python3 samples.py
```

For each start, set the following environment from the private directory. Default PORT is 3443.

```bash
export MR_DIR="$HOME/.mediarip-local"
export MR_CERT="$MR_DIR/server.pem" MR_KEY="$MR_DIR/server.key"
export MR_INVITES="$(paste -sd, "$MR_DIR/verifiers")"
python3 beta.py
```

Open https://127.0.0.1:3443/ on that machine. Verify the certificate locally before using it. Read owner.invite privately with your password manager. Sign in, choose Load samples and select a quality. After Clear, type samples. Feedback drafts stay on the device. Copy the report and send it manually over the invitation channel, with no private data or links. The beta does not receive the report.

## Credentials and shutdown

Use only the generated 256-bit random passwords. SHA-256 here verifies high-entropy random tokens and is unsuitable for human-created passwords. The helper exclusively creates a mode 0600 file outside the project and writes only its verifier to stdout. Keep both private. Never commit secrets, paste them into chat, place them in URLs, or distribute the project working directory with local secrets. No real tester invitation was created in the shipped files.

For a future approved release, create one invitation per tester with `python3 invite.py "$MR_DIR/tester01.invite" >> "$MR_DIR/verifiers"` and record which line belongs to which tester privately. Transfer the password separately through a trusted encrypted channel only after host and access approval. Up to 32 lines are accepted. Remove the corresponding verifier to revoke, generate a replacement to rotate, repeat the environment exports and restart. One session per invitation. Restart invalidates all sessions and resets counters. Logout invalidates the current session. Stop with Ctrl+C to disable the beta. Downloaded copies cannot be recalled. The invite identifies a bearer, so sharing it transfers access.

## Controls

Settings use POSTDROP_ followed by each name below. The legacy prefix preserves compatibility. These defaults apply to python3 beta.py, one process. Monitor aggregate reserved bytes in the local console. Each response reserves its entire planned media size, including partial ranges and ZIPs, before sending. A cancellation does not refund it.

| Setting | Default | Scope |
|---|---:|---|
| SESSIONS / SESSION_MINUTES | 8 / 240 | Concurrent sessions and absolute lifetime |
| LOGIN_RPM | 10 | All login submissions per minute across invitations |
| SESSION_RPM / GLOBAL_RPM | 60 / 180 | Sample API and file requests per invite and process |
| WORKERS / TRANSFERS | 12 / 2 | Connections including TLS negotiation, simultaneous transfers |
| FILE_MIB / BUNDLE_MIB | 24 / 32 | Single file and prebuilt archive |
| BANDWIDTH_MIB / DAILY_MIB | 48 / 96 | Rolling minute and UTC day of reserved sample media |
| IO_SECONDS / TRANSFER_SECONDS | 8 / 90 | Socket timeout and transfer deadline |
| HEADER_KIB / BODY_KIB | 32 / 64 | Header and ZIP form limits. Login accepts at most 999 bytes |
| LOOKUPS / PROBES / PROVIDER_RPM | 1 / 2 / 6 | Reserved development controls. No external adapter in beta dispatch |

Day and minute budgets do not cover TLS, headers, HTML, metadata, invalid requests, retries outside the process or other services. In-memory counters reset on restart. They cannot guarantee a financial cap. A shared login limit can temporarily lock everyone out. Before any network deployment, require a trusted HTTPS edge, persistent shared quotas, ingress abuse controls, no payment method, provider confirmation, disabled paid upgrades, verified private source access, documented platform permission, approved media and a separate external test pass. Do not simply change the bind address.

## Release management

Keep main for development. The local beta-local worktree uses a separate checkout, certificate, secrets and port. Promote only reviewed, tested commits by explicit tag. No automatic publication. Rebuild samples in each checkout. For a rollback, stop the service and use a fresh detached worktree at a previously tested **beta** tag. Never use the unauthenticated development tag as an externally served fallback. This is the first beta, so stop it if it fails. No remote is configured.

Run `python3 -m unittest discover` with OpenSSL installed. For browser checks add Playwright for Python, /usr/bin/chromium, FFmpeg and ffprobe. Run `python3 tests/browser.py` and `python3 -m tests.beta_browser` after generating samples. Provide an optional directory outside the repository to the latter for screenshots. Tests use temporary certificates and generated credentials. Do not run development live tests against the beta.
