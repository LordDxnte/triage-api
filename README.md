<p align="center">
  <img src="docs/banner.svg" alt="triage-api: messages in; priorities, summaries and draft replies out" width="100%">
</p>

<p align="center">
  <a href="https://github.com/LordDxnte/triage-api/actions/workflows/ci.yml"><img src="https://github.com/LordDxnte/triage-api/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI status"></a>
  <img src="https://img.shields.io/badge/Python-3.11+-3776AB?logo=python&logoColor=white" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-async-009688?logo=fastapi&logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/PostgreSQL-or_SQLite-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL or SQLite">
  <img src="https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white" alt="Docker">
</p>

<p align="center">
  <a href="https://lorddxnte.github.io/triage-api/"><b>Live demo</b></a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#api">API</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#deploy">Deploy</a> ·
  <a href="#design-notes">Design notes</a>
</p>

**triage-api** takes in emails, tickets and webhooks, and has an LLM work out what each one is, how
urgent it is and how to answer it. Anything important goes straight to Telegram.

- **No duplicates.** A database constraint makes ingestion idempotent, even for simultaneous
  requests.
- **AI output you can rely on.** Every response must pass a Pydantic schema. Transient errors are
  retried with backoff, and lasting ones are stored on the event.
- **Nothing gets lost.** Events interrupted by a crash or restart are found and triaged again.
- **Runs without keys.** `MOCK_LLM=true` replaces Groq with deterministic keyword rules.

<p align="center">
  <a href="https://lorddxnte.github.io/triage-api/"><img src="docs/dashboard.png" alt="Dashboard with messages grouped by how soon they need attention, and one open with its summary and suggested reply" width="100%"></a>
</p>

**[Try the live demo](https://lorddxnte.github.io/triage-api/)**: it runs on sample data in your browser, with nothing to install.

## Quick start

You need [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:create_app --factory --reload
```

Open the dashboard at <http://localhost:8000> and enter the `API_KEY` from `.env`. The interactive
API docs are at <http://localhost:8000/docs>. To add some sample events, run this in a second
terminal:

```bash
uv run python scripts/seed_demo.py
```

The example `.env` uses SQLite and the mock LLM. For real triage, set `MOCK_LLM=false` and
`GROQ_API_KEY`.

## How it works

```mermaid
flowchart LR
    client[Client] -->|X-API-Key| api[FastAPI]
    api -->|queued event| db[(Database)]
    db <-->|claim, save result| worker[Triage worker]
    worker <-->|validated JSON| llm[Groq or mock]
    worker -->|high / urgent| telegram[Telegram]
```

The API answers as soon as an event is stored, and triage starts in a background task. A recovery
loop checks every minute for events whose triage was interrupted.

An event moves through these statuses:

```mermaid
stateDiagram-v2
    direction LR
    [*] --> queued
    queued --> processing
    processing --> triaged
    processing --> failed
    triaged --> resolved
    triaged --> archived
    failed --> resolved
    failed --> archived
```

You can also resolve or archive an event before triage finishes. It then stays closed, and any late
triage result is discarded.

## Use it on your own inbox

The service can watch a Gmail inbox, or any other that allows IMAP with a password, and triage new
email as it arrives.

1. Create an [app password](https://myaccount.google.com/apppasswords). Google requires 2-step
   verification for this.
2. Set `TRIAGE_PROFILE=personal`, `MAIL_ADDRESS` and `MAIL_APP_PASSWORD` in `.env`.
3. Run `uv run alembic upgrade head`, then restart the service.

Fill in **About me** on the dashboard to have email judged by what matters to you. Job posts, for
example, are compared with your skills and experience: a realistic match is important, one that is
out of reach is not. Moving a message to another group teaches it too: your last 10 corrections go
along with each new message.

It starts with email that arrives from then on. The inbox is opened read-only: nothing is sent,
deleted or marked as read. The text of each email does go to Groq and is stored in your database.
Emails containing a `MAIL_SKIP` word, such as login codes, are neither sent nor stored.

## API

Every `/v1` route needs the `X-API-Key` header.

| Endpoint | Purpose |
|---|---|
| `GET /health` | Service and database status; 503 if the database is unreachable |
| `POST /v1/events/ingest` | Store an event and queue triage: 202 if new, 200 if already known |
| `GET /v1/events` | List events; filter by `status` (repeatable), `priority`, `category`; page with `limit`, `offset` |
| `GET /v1/events/{id}` | One event with its triage result |
| `PATCH /v1/events/{id}` | Set status to `resolved` or `archived`, set `notes`, or correct the `priority` |
| `POST /v1/events/close`, `/reopen` | Resolve up to 100 events at once, or undo that |
| `POST /v1/events/retriage` | Triage open events again, except those you corrected |
| `GET`, `PUT /v1/preferences` | Who you are and what matters to you, which the LLM takes into account |
| `GET /v1/stats` | Counts by status, priority and category |

<p align="center">
  <img src="docs/api-docs.png" alt="Interactive API documentation listing every endpoint" width="760">
</p>

### Examples

Ingest an event. Sending the same `source` and `external_id` again returns the stored event.

```bash
curl -X POST http://localhost:8000/v1/events/ingest \
  -H "X-API-Key: dev-key-change-me" -H "Content-Type: application/json" \
  -d '{"source": "email", "external_id": "msg-1001", "sender": "dana@example.com",
       "subject": "Checkout is down", "body": "Customers get a 500 error when they pay."}'
```

Read it back with its triage result, using the `id` from the response:

```bash
curl http://localhost:8000/v1/events/EVENT_ID -H "X-API-Key: dev-key-change-me"
```

```json
{
  "status": "triaged",
  "triage": {
    "priority": "urgent",
    "category": "bug",
    "summary": "Checkout service returning 500 errors during payment",
    "suggested_reply": "Hi,\n\nThank you for letting us know. Could you please share any additional details that might help us investigate? For example:\n- When did the issue first appear?\n- Is it happening for all customers or only specific regions/accounts?\n- Any relevant logs or error messages you can provide?\n\nWe’ll look into it as soon as we have more information.\n\nThank you.",
    "confidence": 0.95,
    "latency_ms": 848
  }
}
```

This is real output from `openai/gpt-oss-20b` on Groq, which took under a second. The full response
also contains the original event and timestamps. With `MOCK_LLM=true`, the texts are
simple placeholders.

List, update and count:

```bash
curl "http://localhost:8000/v1/events?priority=urgent&limit=10" -H "X-API-Key: dev-key-change-me"

curl -X PATCH http://localhost:8000/v1/events/EVENT_ID \
  -H "X-API-Key: dev-key-change-me" -H "Content-Type: application/json" \
  -d '{"status": "resolved", "notes": "Payment provider fixed it"}'

curl http://localhost:8000/v1/stats -H "X-API-Key: dev-key-change-me"
```

## Configuration

Settings come from environment variables or `.env`. The service refuses to start if they are
incomplete.

| Variable | Default | Notes |
|---|---|---|
| `API_KEY` | required | At least 8 characters |
| `DATABASE_URL` | `./triage.db` (SQLite) | Plain `postgresql://` URLs work as they are |
| `MOCK_LLM` | `false` | `true` needs no Groq key |
| `GROQ_API_KEY` | | Required unless `MOCK_LLM=true` |
| `GROQ_MODEL` | `openai/gpt-oss-20b` | |
| `LLM_TIMEOUT_SECONDS` | `20` | Per attempt |
| `LLM_MAX_ATTEMPTS` | `3` | |
| `TRIAGE_PROFILE` | `support` | `personal` switches to categories for your own inbox |
| `MAIL_ADDRESS`, `MAIL_APP_PASSWORD` | | Set both to turn email checking on |
| `MAIL_HOST` | `imap.gmail.com` | |
| `MAIL_CHECK_SECONDS` | `180` | At least 60 |
| `MAIL_SKIP` | login codes and password resets | Comma-separated; emails containing any of these are ignored |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | | Set both to turn alerts on |
| `STALE_AFTER_SECONDS` | `600` | When unfinished events are triaged again |
| `RECOVERY_INTERVAL_SECONDS` | `60` | How often to look for them |
| `LOG_LEVEL` | `INFO` | |

## Development

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run alembic revision --autogenerate -m "describe the change"
```

The tests use temporary SQLite databases and make no calls to Groq or Telegram. To run them on
PostgreSQL, set `TEST_DATABASE_URL` to an empty database: the tests drop its `events` table.

[GitHub Actions](.github/workflows/ci.yml) runs the suite on Python 3.11 and 3.13 and on
PostgreSQL, then builds the Docker image and triages an event in the running container.

## Docker

```bash
docker build -t triage-api .
docker run --rm -p 8000:8000 --env-file .env triage-api
```

The container applies migrations when it starts. Its SQLite file disappears with the container, so
use PostgreSQL for anything you want to keep.

## Deploy

### Render

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/LordDxnte/triage-api)

[render.yaml](render.yaml) creates the service and a PostgreSQL database and generates `API_KEY`;
Render asks you for `GROQ_API_KEY`. To get alerts, add the two Telegram variables afterwards.

On the free plan, the service sleeps after 15 minutes without traffic, and the database expires 30
days after it is created.

### Railway

1. Create a project from your fork of this repository. Railway detects the Dockerfile.
2. Add a PostgreSQL database to the project.
3. On the service, set `API_KEY`, `GROQ_API_KEY` and `DATABASE_URL=${{Postgres.DATABASE_URL}}`.
4. Set the health check path to `/health` and generate a public domain.

## Design notes

- **Background work runs in the API process.** That keeps the service to one deployable unit. Each
  event is claimed atomically, so several instances can share a database. At high volume, move
  `TriageWorker` behind a real queue.
- **Failed events are not retried automatically** once their attempts are used up. Ingesting them
  again returns the stored event and does not restart triage.
- **Event text is untrusted.** The prompt tells the model to ignore instructions inside it, and the
  output can only fill fixed fields. Still, review `suggested_reply` before sending it. The
  dashboard shows event text as plain text only, backed by a strict Content Security Policy.
- **The dashboard is plain HTML, CSS and JavaScript** on top of the public API, with no build step.
  Add `?demo` to its address to run it on sample data, without the backend.
