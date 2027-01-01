# triage-api

A small backend service that takes in events (emails, tickets, webhooks), has an LLM triage each
one in the background, and sends a Telegram alert when something is important.

- **Idempotent ingestion:** a database constraint handles retries, even simultaneous ones.
- **Validated AI output:** every LLM response must pass a Pydantic schema. Transient errors are
  retried with backoff; lasting ones are stored on the event.
- **Survives restarts:** unfinished events are found and triaged again.
- **Runs without keys:** `MOCK_LLM=true` replaces Groq with deterministic keyword rules.

**Stack:** Python 3.11+, FastAPI, Pydantic v2, SQLAlchemy 2.0 (async), Alembic, SQLite or
PostgreSQL, Groq, uv.

## Architecture

```mermaid
flowchart LR
    client[Client] -->|X-API-Key| api[FastAPI]
    api -->|store as queued| db[(SQLite / PostgreSQL)]
    api -->|background task| worker[Triage worker]
    recovery[Recovery loop] -->|stale events| worker
    worker <-->|claim event, save result| db
    worker <-->|JSON, checked by Pydantic| llm[Groq or mock]
    worker -->|high / urgent| telegram[Telegram]
```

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

## Quick start

You need [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:create_app --factory --reload
```

Interactive docs are at <http://localhost:8000/docs>. The example `.env` uses SQLite and the mock
LLM. For real triage, set `MOCK_LLM=false` and `GROQ_API_KEY`.

## API

Every `/v1` route needs the `X-API-Key` header.

| Endpoint | Purpose |
|---|---|
| `GET /health` | Service and database status; 503 if the database is unreachable |
| `POST /v1/events/ingest` | Store an event and queue triage: 202 if new, 200 if already known |
| `GET /v1/events` | List events; filter by `status`, `priority`, `category`; page with `limit`, `offset` |
| `GET /v1/events/{id}` | One event with its triage result |
| `PATCH /v1/events/{id}` | Set status to `resolved` or `archived`, and/or set `notes` |
| `GET /v1/stats` | Counts by status, priority and category |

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
    "summary": "[mock] dana@example.com: Checkout is down",
    "suggested_reply": "Thanks for getting in touch. We are looking into this.",
    "confidence": 0.9,
    "latency_ms": 0
  }
}
```

(Shortened: the response also contains the original event and timestamps.)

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

The tests use temporary SQLite databases and make no network calls.

## Docker

```bash
docker build -t triage-api .
docker run --rm -p 8000:8000 --env-file .env triage-api
```

The container applies migrations when it starts. Its SQLite file disappears with the container, so
use PostgreSQL for anything you want to keep.

## Deploy

Push this project to its own GitHub repository first.

### Render

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/YOUR_USERNAME/triage-api)

Replace `YOUR_USERNAME` in the link above. [render.yaml](render.yaml) creates the service and a
PostgreSQL database and generates `API_KEY`; Render asks you for `GROQ_API_KEY`. To get alerts, add
the two Telegram variables to the service afterwards.

On the free plan, the service sleeps after 15 minutes without traffic, and the database expires 30
days after it is created.

### Railway

1. Create a project from your GitHub repository. Railway detects the Dockerfile.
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
  output can only fill fixed fields. Still, review `suggested_reply` before sending it.
