# 🐛 Bug Eater

A Telegram bot that swallows bug reports and spits out Jira tickets.

Send the bot a screenshot with a caption, and it creates a Jira issue with the
caption as the summary/description and the **raw image attached**. No OCR, no
image analysis — the screenshot is streamed from Telegram straight into Jira,
in memory, never touching disk.

```
Telegram user ──▶ Telegram servers ──▶ POST /webhook (FastAPI)
                                            │
                                            ├─▶ download largest photo → io.BytesIO
                                            ├─▶ jira.create_issue(type=Bug)
                                            ├─▶ jira.add_attachment(buffer)
                                            └─▶ reply "✅ Ticket created successfully: PROJ-123"
```

## Stack

| Piece | Choice |
| --- | --- |
| Language | Python 3.11+ |
| Web framework | FastAPI + Uvicorn |
| Telegram | `python-telegram-bot` v21 (async, webhook mode) |
| Jira | `jira` (official Atlassian SDK, run off-thread) |
| Packaging | Docker + Docker Compose |

## Layout

```
main.py           FastAPI app, lifespan webhook wiring, Telegram handlers
jira_service.py   Async wrapper around the synchronous Jira SDK
config.py         .env loading + validation
Dockerfile        Production image (non-root, slim)
docker-compose.yml
.env.example      Copy to .env and fill in
```

## Configuration

Copy the template and fill it in:

```bash
cp .env.example .env
```

| Variable | Required | What it is / where to get it |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | ✅ | Message [@BotFather](https://t.me/BotFather) → `/newbot` → copy the token. |
| `TELEGRAM_WEBHOOK_URL` | ✅ | Public **HTTPS** base URL of this service, no trailing slash. The bot registers `<URL>/webhook`. Locally, this is your ngrok URL. |
| `TELEGRAM_WEBHOOK_SECRET` | optional | Random string Telegram echoes in the `X-Telegram-Bot-Api-Secret-Token` header. When set, requests without it get a 403. Strongly recommended. |
| `JIRA_SERVER_URL` | ✅ | e.g. `https://your-company.atlassian.net` |
| `JIRA_USER_EMAIL` | ✅ | Atlassian account email that owns the API token. |
| `JIRA_API_TOKEN` | ✅ | Create at [id.atlassian.com → API tokens](https://id.atlassian.com/manage-profile/security/api-tokens). |
| `JIRA_PROJECT_KEY` | ✅ | Project key tickets land in, e.g. `PROJ`. |
| `JIRA_ISSUE_TYPE` | optional | Defaults to `Bug`. Must exist in that project. |

The app validates all required variables at import time and fails fast with a
clear message if one is missing.

## Run it locally (Docker + ngrok)

Telegram only delivers webhooks to a public HTTPS URL, so local development
needs a tunnel.

**1. Start the tunnel** (in its own terminal):

```bash
ngrok http 8000
```

Copy the `https://....ngrok-free.app` forwarding URL.

**2. Point `.env` at it:**

```bash
TELEGRAM_WEBHOOK_URL=https://a1b2c3d4.ngrok-free.app
```

**3. Bring the service up:**

```bash
docker compose up --build
```

On startup you should see the Jira connection succeed and:

```
Webhook registered at https://a1b2c3d4.ngrok-free.app/webhook
```

**4. Test it:** open your bot in Telegram, send `/start`, then send a
screenshot with a caption like:

```
Checkout button dead on mobile
Tapping "Pay now" on iOS Safari does nothing. Repro: add item → checkout → tap.
```

You get back `✅ Ticket created successfully: PROJ-123` with a link, and the
screenshot is on the ticket.

> ⚠️ ngrok's free URL changes every restart. When it does, update
> `TELEGRAM_WEBHOOK_URL` and restart the service so the webhook re-registers.

### Without Docker

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000 --reload
```

### Useful commands

```bash
docker compose up --build -d     # start detached
docker compose logs -f           # tail logs
docker compose down              # stop (deletes the webhook cleanly)
curl localhost:8000/health       # liveness check
```

## How reports map to Jira

| Telegram | Jira |
| --- | --- |
| First non-empty line of caption/text | Summary (trimmed to 255 chars) |
| Full caption/text + reporter metadata | Description |
| Highest-resolution `PhotoSize` | Attachment |
| — | Issue type `Bug` (configurable), project `JIRA_PROJECT_KEY` |

Supported message shapes:

- **Photo + caption** — the intended path.
- **Photo, no caption** — ticket titled `Bug report from @user`, image attached.
- **Text only** — ticket with no attachment.
- Anything else (stickers, voice notes, …) gets a polite nudge.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/webhook` | Telegram update receiver. Verifies the secret token, queues the update, returns `200` immediately. |
| `GET` | `/health` | Liveness probe. |
| `GET` | `/docs` | Swagger UI (FastAPI default). |

## Notes & known behaviour

- **Media groups:** sending several screenshots at once makes Telegram deliver
  one update per photo, so you get one ticket per image. Send one screenshot
  per report, or batch them into a single ticket as a follow-up feature.
- **Uncompressed images:** files sent with "send as file" arrive as documents,
  not photos, and aren't handled yet. Send them as regular photos.
- **Jira description format:** the SDK talks REST v2, so descriptions are plain
  text/wiki markup rather than ADF. This works on both Jira Cloud and Server.
- The Jira SDK is synchronous; every call runs via `asyncio.to_thread` so the
  event loop stays responsive.

## Deploying

Any host that gives you a public HTTPS URL works — set `TELEGRAM_WEBHOOK_URL`
to it, drop ngrok, and run the same image. The container listens on `8000` and
runs as a non-root user.
