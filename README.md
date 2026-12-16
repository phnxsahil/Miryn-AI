<p align="center">
  <img src="miryn/frontend/public/miryn-logo.png" width="96" alt="Miryn logo" />
</p>

<h3 align="center">Miryn</h3>

<p align="center"><i>An AI companion that remembers you between conversations.</i></p>

<p align="center">
  <a href="https://miryn-ai.vercel.app"><b>Live app</b></a> &nbsp;·&nbsp;
  <a href="https://miryn-ai.vercel.app/changelog">Changelog</a> &nbsp;·&nbsp;
  <a href="#how-a-reply-is-built">How it works</a> &nbsp;·&nbsp;
  <a href="#run-it-locally">Run it</a> &nbsp;·&nbsp;
  <a href="#docs">Docs</a>
</p>

---

Most chat products start every conversation from zero. Miryn keeps a memory of the person it is talking to: what was said, what mattered, and how their sense of themselves has shifted over time.

It is built as a working product, not a demo reel. Conversations stream, memories are retrieved before each reply, and a background worker turns finished conversations into updates to a versioned identity profile.

## What it does

| | |
|---|---|
| **Remembers across sessions** | Hybrid retrieval over stored memories (semantic similarity, recency, importance) runs before the model sees the message. |
| **Keeps a versioned identity** | Traits, values, beliefs, emotions, patterns, conflicts and open loops are tracked per person. Every change is written as a new version and logged, so nothing is silently overwritten. |
| **Reflects in the background** | Celery workers read finished conversations for emotional signals, recurring patterns and unfinished threads, then feed the identity engine. |
| **Stays in the user's control** | Stored memories can be inspected, exported and deleted. Deleted conversations stay out of the reply prompt. |

## How a reply is built

1. **Retrieve.** The orchestrator pulls candidate memories in three tiers: `transient` context in Redis, `episodic` memories by default, `core` memories for what matters most.
2. **Compose.** Retrieved context and the current identity version are assembled into the prompt.
3. **Stream.** The FastAPI SSE endpoint streams tokens back to the Next.js client as they arrive.
4. **Reflect.** Once the conversation is stored, a Celery task extracts signals and the identity engine records any new version.

Miryn runs on Gemini. The service layer also carries adapters for OpenAI, Anthropic and Vertex behind the same interface, selected with `LLM_PROVIDER`, but only Gemini is exercised in production.

## Stack

| Layer | Choice |
|---|---|
| Frontend | Next.js 14 App Router, React, TypeScript, Tailwind, Zustand |
| API | FastAPI, Pydantic, SQLAlchemy |
| Data | PostgreSQL with pgvector (Supabase client path where configured) |
| Cache and jobs | Redis, Celery worker, Celery beat |
| Models | Gemini in production; OpenAI, Anthropic and Vertex adapters sit in the same service layer |
| Ship | Docker Compose locally, Render blueprint in production |

## Run it locally

<details>
<summary><b>Docker (recommended)</b></summary>

Requires Docker Desktop and a Gemini API key.

```bash
cd miryn
cp .env.example .env
```

Set at least these in `miryn/.env`:

```dotenv
DATABASE_URL=postgresql+psycopg2://postgres:postgres@postgres:5432/miryn
REDIS_URL=redis://redis:6379/0
LLM_PROVIDER=gemini
GEMINI_API_KEY=your-key
SECRET_KEY=generate-a-long-random-secret
ENCRYPTION_KEY=generate-a-fernet-key-or-use-a-long-random-value
```

```bash
docker compose up -d --build
```

Frontend on http://localhost:3000, API on http://localhost:8000, API docs on http://localhost:8000/docs, Postgres on 5432, Redis on 6379.

Generate a secret with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.

</details>

<details>
<summary><b>Without Docker</b></summary>

Needs Python 3.11, a reachable PostgreSQL (or Supabase) database and Redis.

```bash
cd miryn/backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

```bash
cd miryn/frontend
npm install
npm run dev
```

Point `NEXT_PUBLIC_API_URL` at the backend in `miryn/frontend/.env`. Backend variables are documented in `miryn/backend/.env.example`.

</details>

<details>
<summary><b>Checks</b></summary>

```bash
# backend tests
cd miryn/backend && SECRET_KEY=test pytest -q

# frontend lint and encoding checks
cd miryn/frontend && npm run verify
```

CI runs the same two suites, plus a safety-regression pass and a landing-page reveal check.

</details>

## Layout

```text
miryn/
├── backend/
│   ├── app/api/        HTTP routers
│   ├── app/services/   memory, identity, reflection, LLM
│   ├── app/workers/    Celery tasks
│   └── migrations/     schema and pgvector setup
├── frontend/           Next.js app
└── docker-compose.yml  local stack
```

Postgres loads `backend/migrations/` only when the data volume is created for the first time. Apply new migrations by hand on an existing volume.

## Docs

The working notes live in `docs/`, with two exceptions that stay at the repo root because tooling reads them from there: `AGENTS.MD` and `GEMINI.md`.

- `docs/SOP.md` covers how work on this repo is meant to run.
- `docs/design-toolkit.md`, `docs/performance_rationale.md` and the `docs/FIGMA_*` notes hold the UI decisions and their reasons.
- `docs/SENTRY_SETUP.md` and `docs/PRESETS_INSTRUCTIONS.md` cover error reporting and companion presets.
- `docs/AUTH_FIX_SUMMARY.md` and `docs/Miryn_Launch_Handbook.md` are the older audit and launch notes.
- `reports/` holds the longer write-ups: architecture, evaluation, scaling, scenarios.

## Status

Miryn is an alpha. Memory, identity, streaming, reflection and account flows are implemented and running; the system is still being iterated and should be read as a prototype rather than a production service.

## Author

Built by [Sahil Sharma](https://sharmasahil.me).
