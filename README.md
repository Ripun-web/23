# RB WHATSAPP MANAGER

Powered by **RB Developments**

A consent-based WhatsApp management platform: connection pairing, a dark dashboard, a consented message queue, OTP with abuse limits, contacts and CSV import, a REST API, and audit logs. It is one Python service (FastAPI + SQLite + Playwright) with no Node.js, npm, or paid WhatsApp API dependency.

## Important: read before you deploy

- **The browser connection is UNOFFICIAL.** It drives the public WhatsApp Web page in headless Chromium. WhatsApp can change that page at any time, and it can restrict or ban the linked account. This project does not claim official API access or guaranteed account safety.
- **For official messaging, use the WhatsApp Business Platform (Cloud API).** This build does not include it.
- **Consent is enforced in code.** A message or OTP is only queued for a number with a recorded opt-in and no opt-out. Opt-outs are permanent from the dashboard. Nothing is sent to numbers without consent, and nothing is sent by scraping contacts.
- Do not use this project for unsolicited messages, mass marketing, or bypassing WhatsApp limits.

## Deploy on Railway

1. Push this folder to a GitHub repository (or upload the ZIP). No SSH keys are needed.
2. In Railway: **New Project → Deploy from GitHub repo** (or **Deploy from local**). Railway builds the `Dockerfile` automatically.
3. **Add a volume** to the service, mounted at **`/data`**. This is the only manual step. It keeps the admin PIN, sessions, the database, uploads and the linked WhatsApp profile across restarts. Without it, the PIN and linked device reset on every redeploy.
4. Open the generated Railway domain and wait for the health check (`/api/health`) to pass.

No `.env` file or environment variables are required. `PORT` is detected automatically and the server binds to `0.0.0.0`.

## First-run login

On first boot the app generates an 8-digit admin PIN and prints it in the service logs:

```
FIRST BOOT: admin login PIN is 12345678
```

Open the site, go to Sign in, and enter the PIN. The PIN is stored only as a salted PBKDF2 hash and is never shown again. Change it from **Security → Change admin PIN**.

Lost the PIN? Run `python start.py --reset-pin` in the service shell (Railway: service → Shell). It issues a new PIN and signs out all sessions.

## Connecting WhatsApp

1. Open **WhatsApp Connection**. A QR code appears once the browser starts (this can take about a minute).
2. On your phone: WhatsApp → Settings → **Linked devices** → **Link a device**, then scan the code.
3. The status changes to **connected**. The browser session persists in `/data/wa-profile` across restarts.
4. To disconnect, press **Clear local session**, then also remove the linked device on your phone. Clearing locally does not unlink it on the phone.

If the page stops working, use **Refresh QR**. The supervisor restarts the browser with backoff after a crash.

## Sending

- **Send Message / Send Media** queue messages. A queued message is not a sent message. The status moves to `sent` or `delivered` only after WhatsApp Web confirms it, and to `failed` otherwise.
- Messages go out one at a time with a configurable delay (Settings). Identical recent messages are blocked unless you force them.
- A send that is not confirmed is marked failed and **not** retried automatically, to avoid duplicates. Check the chat before resending.

## REST API

Interactive docs: `/api/docs`. Authenticate with a dashboard session (cookie) or with a bearer key from **Security → Generate new API key** (shown once):

```
curl -H "Authorization: Bearer rbwm_..." https://YOUR-DOMAIN/api/status
curl -X POST -H "Authorization: Bearer rbwm_..." -H "Content-Type: application/json" \
     -d '{"phone":"+919876543210","message":"Hello"}' https://YOUR-DOMAIN/api/message/send
```

Dashboard writes need the `X-CSRF-Token` header. API-key writes do not. Rate limits apply per client (Settings).

Public endpoints: `/api/health`, `/api/version`. Everything else requires authentication.

## Data layout (`/data`)

| Path | Contents |
|---|---|
| `rb_whatsapp.sqlite3` | All application data (WAL mode) |
| `secrets.json` | Session secret (generated on first boot, mode 600) |
| `uploads/` | Validated media, stored under random names |
| `wa-profile/` | Linked WhatsApp browser profile |
| `logs/` | Application log directory |

## Testing

Run locally: `pip install -r requirements-dev.txt && python -m pytest tests`

Results for this build: **35 tests passed**. They cover login and PIN rules, session cookies, CSRF enforcement, API key authentication and rotation, rate limiting, the consent gate, opt-out and withdrawn consent, duplicate blocking, CSV validation, upload validation (extension allow-list, magic bytes, path traversal), OTP cooldown, expiry, attempt limits and redaction, settings bounds, WebSocket authentication, queue behaviour (only confirmed sends are marked sent), and the manager's confirmation logic.

Also verified by running the server: first-boot PIN in logs, health check, auth enforcement, login, dashboard and static assets served, security headers present, and the `--reset-pin` command.

## Known limitations

- **Live WhatsApp Web was not tested in the build environment.** Chromium could not be downloaded there, so the browser automation, QR capture, and send flow are implemented against WhatsApp Web's public selectors but were not exercised against the live site. Selectors may need updates when WhatsApp changes its page.
- **Media sending** follows WhatsApp Web's attachment flow and is not verified against the live site.
- **Audio and video** use the same path as documents, also unverified.
- **Location messages** are not supported by the browser connection and return HTTP 501.
- **Multiple linked sessions** are not implemented. The architecture supports one connection.
- **Inbound replies and STOP keywords** are not processed. Opt-outs must be recorded from the dashboard or API.
- **Opt-outs are permanent** from the dashboard. Removing one requires a database change by the operator, which is intentional.
- **Docker image build** was not run in the build environment, because no Docker daemon was available. Dependencies are pinned to the versions the test suite ran against.
- **Single worker.** Run one replica. Scale-out would need a shared queue and a shared browser session, which this build does not provide.

## Project layout

```
app/            FastAPI app: config, database, models, security, deps, bootstrap
app/routes/     auth, pages (dashboard), api (REST)
app/services/   activity, settings, phone, contacts, messaging, otp, uploads, queue_worker
app/whatsapp/   Playwright-based WhatsApp Web manager (UNOFFICIAL)
app/templates/  login and dashboard (Jinja2)
app/static/     CSS and vanilla JavaScript
tests/          pytest suite
start.py        launcher (binds 0.0.0.0, reads PORT, --reset-pin)
Dockerfile, railway.json, requirements.txt
```

## License

MIT. See LICENSE. © RB Developments.
