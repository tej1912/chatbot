# RAG Chat Assistant

Retrieval-augmented support chatbot for a website. Free-tier friendly in
development, with a security/cost-control layer for production.

## How a message flows

```
widget ──POST /v1/session (captcha once)──► signed session token
widget ──POST /v1/chat + X-Session-Token──► FastAPI
   API layer : token check → per-IP/min → per-IP/day → per-session/min   (429 if exceeded)
   1 regex guard        2 smalltalk (canned, free)
   3 NeMo Guardrails    (optional LLM self-check, GUARDRAILS_MODE=nemo)
   4 follow-up → standalone question (1 tiny LLM call, only if history exists)
   5 embed (OpenAI) + answer cache
   6 hybrid retrieval: pgvector cosine + Postgres full-text, fused
   7 confidence below threshold → "not sure" WITHOUT calling the LLM
   8 global daily message/token cap (refuses before paying)
   9 tiered LLM streamed over SSE: OpenAI → Groq → OpenRouter free models (next one only if the
     previous fails before its first word)
  10 output PII check → cache → Redis history → Postgres log
```

## Quick start (local)

1. `cp .env.example .env` and fill in:
   - `DATABASE_URL`: your Neon connection string (see `.env.example`; needs `postgresql+psycopg2://`, `sslmode=require` and `options=endpoint%3D<ep-id>`)
   - `OPENAI_API_KEY` (platform.openai.com): main chat model **and** embeddings
   - `GROQ_API_KEY` (console.groq.com): first fallback, also used by the NeMo safety check unless `GUARD_PROVIDER=openai`
   - `OPENROUTER_API_KEY` (optional, openrouter.ai): last fallback, free models listed in `OPENROUTER_MODELS`
   - `EMBEDDING_PROVIDER=openai`, `EMBEDDING_MODEL=text-embedding-3-small`, `EMBEDDING_DIM=384` (vectors are asked at 384 numbers, so the database columns stay the same)
   - `SESSION_SECRET`: generate with `python -c "import secrets; print(secrets.token_urlsafe(32))"`
   - `ADMIN_AUTH=false` (default): the admin console has **no login**. Read "Admin access" below first. Set `ADMIN_AUTH=true` plus `ADMIN_API_KEY` (24+ chars) to require the `X-Admin-Key` header again.
   - `CORS_ORIGINS`: the web portal and admin console addresses (e.g. `http://localhost:5173,http://localhost:5174`)
   - For quick local testing you may set `APP_ENV=development` (relaxes the secret checks, enables `/docs`)
2. `docker compose up -d --build` (one compose file: backend + Redis. The first build is slow because it compiles NeMo's
   `annoy` dependency. Embeddings come from OpenAI, so there is no local model in the image. There is no local Postgres: the database is Neon.)
3. `curl http://localhost:8000/readyz` returns `{"status":"ok","database":true,...}`
4. Add content: open the admin console and upload your PDFs (Knowledge section), or use the API (add the header only when `ADMIN_AUTH=true`):
   ```powershell
   $h = @{ "X-Admin-Key" = "YOUR_ADMIN_API_KEY" }
   $body = @{ title="Pricing"; url="https://yoursite.com/pricing"; category="pricing"; text="# Free plan`n..." } | ConvertTo-Json
   Invoke-RestMethod -Uri http://localhost:8000/v1/ingest -Method Post -Headers $h -ContentType "application/json" -Body $body
   ```
   Re-running with the same `url` or title **replaces** the old version (no duplicates)
   and clears cached answers.
5. Frontend lives in the sibling folder `chatbot-frontend`: `chatbot/FloatingChatWidget.tsx` (React + TypeScript chat for your web portal) and `admin-console/` (separate React admin app). See its README.

**Switching embedding model or provider** (for example local to OpenAI): re-upload every document, flush Redis keys `chatbot:*`, and re-check `RETRIEVAL_CONFIDENCE_THRESHOLD` (similarity scores are on a different scale).

After code changes: `docker compose up -d --build`. Your data lives in Neon, so rebuilding or deleting containers never touches it
(see `DB.md`). Redis only holds short-term data and can be wiped safely.

## API

Admin rows below need `X-Admin-Key` only when `ADMIN_AUTH=true`; with `ADMIN_AUTH=false` they are open.

| Endpoint | Auth | Purpose |
|---|---|---|
| `POST /v1/session` | captcha (if configured) | issue signed session token |
| `POST /v1/chat` | `X-Session-Token` | SSE answer stream |
| `POST /v1/ingest` | `X-Admin-Key` | add/replace a document (text) |
| `POST /v1/ingest/pdf` | `X-Admin-Key` | add/replace from PDF (multipart, ≤20MB) |
| `GET /v1/documents` | `X-Admin-Key` | list documents + chunk counts |
| `DELETE /v1/documents/{id}` | `X-Admin-Key` | delete a document |
| `GET /v1/admin/stats?days=30` | `X-Admin-Key` | totals, daily series, cost by model (admin console) |
| `GET /v1/admin/conversations` | `X-Admin-Key` | search/filter/paginate saved questions and answers |
| `GET /v1/admin/pricing` | `X-Admin-Key` | model price table used for cost estimates |
| `GET /v1/admin/usage` | `X-Admin-Key` | today's AI messages/tokens vs daily caps |
| `DELETE /v1/admin/events?older_than_days=N` | `X-Admin-Key` | delete old conversations + analytics |
| `GET /healthz` / `GET /readyz` | none | liveness / readiness (DB required, Redis = degraded) |

PDF upload: `curl.exe -X POST http://localhost:8000/v1/ingest/pdf -H "X-Admin-Key: KEY" -F "file=@C:\path\doc.pdf" -F "title=Terms" -F "category=legal"`

## Security model

- **Admin access** (`ADMIN_AUTH`): `false` = no login, anyone who can reach the backend URL can open the dashboard, read conversations, upload and **delete** documents. Use it only behind your own protection (private network, VPN, or a reverse proxy with its own login). `true` = every admin call needs `X-Admin-Key` = `ADMIN_API_KEY`, and the endpoints refuse everything if no key is configured.
- **Server-issued sessions**: clients can't invent session ids, so rotating ids
  doesn't dodge limits. Optional Cloudflare Turnstile is checked once per session.
- **Rate limits**: per session, per IP (minute + day), per IP for new sessions.
  Redis-backed; falls back to in-process counters if Redis is down.
- **Global daily spend cap** (`DAILY_LLM_MESSAGE_CAP`, `DAILY_TOKEN_CAP`):
  the hard stop on your LLM bill. Trade-off: a flood can exhaust the cap and
  block real users for the day — the per-IP limits and captcha are what keep
  that hard to do.
- **`APP_ENV=production` refuses to start** unless `SESSION_SECRET` (32+), a non-`*` `CORS_ORIGINS` and a real `DATABASE_URL` are set, plus `ADMIN_API_KEY` (24+) when `ADMIN_AUTH=true` and `OPENAI_API_KEY` when `EMBEDDING_PROVIDER=openai`. `/docs` is off in production.
- Debug retrieval info is dev-only (ignored in production).

### LLM providers and fallback

Order for every answer and for follow-up rewriting: **OpenAI → Groq → OpenRouter models** (in `OPENROUTER_MODELS` order).
A provider with an empty key is skipped, so you can run on any one of them.

- A provider that fails (timeout, 429, 5xx, any error) or returns an empty answer **before its first word** hands over to the next one.
  Once a provider has started streaming text it never switches, so there are no duplicated or mixed answers.
- If all fail, the visitor sees the friendly "busy" message and the real error is in the logs.
- The admin dashboard records the model that really answered. OpenRouter `:free` models and `openrouter/free` cost $0.
- Default models: `gpt-6-luna` (cheap, fast) for both tiers. `OPENAI_REASONING_EFFORT=none` is needed: GPT-6 models think before answering by default,
  which would use up the 350-token answer limit and give empty answers. `gpt-6.1-sol` and `gpt-6-astra` do not accept `none`.
  Check models and prices at platform.openai.com; override prices with `MODEL_PRICES_JSON`.
- Warnings in the log: `LLM provider X failed before first token`, `LLM fallback: answered by Y`. The API keys are never logged.
- A dead provider can cost its timeout before the next one starts (`OPENAI_TIMEOUT_SECONDS`, `LLM_TIMEOUT_SECONDS`, `OPENROUTER_TIMEOUT_SECONDS`). Lower them if you want faster failover.

### Guardrails: `basic` vs `nemo`

- `GUARDRAILS_MODE=basic` (default): regex only. Free, instant, catches literal attacks.
- `GUARDRAILS_MODE=nemo`: regex first, then **NVIDIA NeMo Guardrails**
  (open-source, free) runs an LLM self-check on every message (~200-400ms).
  The software is free; the **extra LLM call per message is not free** — by
  by default it uses Groq (`GROQ_API_KEY`, `openai/gpt-oss-20b`), so it shares your Groq rate limit.
  Set `GUARD_PROVIDER=openai` to run it on OpenAI instead (`OPENAI_API_KEY`, `OPENAI_FAST_MODEL`, reasoning effort `none`).
  The NeMo check has no fallback: failures or timeouts let the message through (the regex checks already passed). Watch for `NeMo input check failed` in the logs.
  The policy prompt lives in `app/core/nemo_guard.py`; it is built from
  the company constants in `app/core/brand.py` so on-topic questions
  about your products are never over-blocked.
  Only the current message is checked, not multi-turn attack chains.

## Deploy checklist (Railway / Render / Fly / any Docker host)

1. Push the repo to GitHub; deploy this folder (it uses the Dockerfile and honours `$PORT`).
2. Database is Neon (already created). Redis: add a Redis (or Upstash) and set `REDIS_URL`. Keys are prefixed `chatbot:`, so it can be shared.
3. Set env vars (see `.env.example`): `DATABASE_URL`, `REDIS_URL`, `APP_ENV=production`, `ADMIN_API_KEY`, `SESSION_SECRET`,
   `CORS_ORIGINS=https://yoursite.com,https://admin.yoursite.com`, `OPENAI_API_KEY`, `GROQ_API_KEY`, `EMBEDDING_PROVIDER=openai`, `WEB_CONCURRENCY=1` on small hosts.
   Also `ADMIN_AUTH` and, if `true`, `ADMIN_API_KEY` and `SESSION_SECRET`. **Do not expose the admin to the internet with `ADMIN_AUTH=false`.**
   In production the app refuses to start if a required value is missing, and prints which one.
4. Check `https://<backend>/readyz` shows `"database": true`.
5. Upload your documents in the admin console.
6. Set `VITE_CHAT_API_URL` in the web portal (and `VITE_API_BASE` in the admin console) to the backend URL and rebuild them.
   Watch the logs (`retrieval | ... confidence=`) for a week and tune `RETRIEVAL_CONFIDENCE_THRESHOLD`.

## Debugging what was retrieved

Every question logs the standalone question, confidence, and matched chunks:
`docker compose logs backend -f`.

## Tests

```bash
pip install -r requirements.txt pytest && python -m pytest
```
Runs without Postgres/Redis/LLM keys (tests force `ADMIN_AUTH=true`, `EMBEDDING_PROVIDER=local` and an empty `OPENAI_API_KEY`; the fallback tests mock every network call) (all external calls stubbed; Redis-down
fallback is exercised for real). Not covered by tests: the SQL against a real
Postgres, real LLM output quality, the browser widget.

## Still to do (see docs)

- Fallback for the NeMo safety check and for embeddings (only chat answers and rewriting have fallback now)
- Sentry (error alerts)
- Human handoff (the "not sure" message doesn't yet create a ticket/email)
- Alembic migrations (schema changes need manual SQL for now)