# Portfolio RAG Chatbot

A portfolio RAG chatbot over a small synthetic sample knowledge base generated
by [`scripts/generate_sample_data.py`](scripts/generate_sample_data.py). It is
for software demonstration only, not real clinical guidance or medical decisions.
Built by **Tanishq Malvi**.

## Screenshots and demo

- Chat: [`docs/chat.png`](docs/chat.png) (placeholder)
- Login: [`docs/login.png`](docs/login.png) (placeholder)
- Demo GIF/video: [link coming soon](#)
- **Live demo: coming soon**

No screenshots or demo media are included yet.

## Stack

| Area | Technology |
|---|---|
| API | FastAPI |
| Frontend | Next.js 14, React 18 |
| LLM | Groq `openai/gpt-oss-20b` |
| Embeddings | fastembed `BAAI/bge-small-en-v1.5` |
| Reranker | `cross-encoder/ms-marco-MiniLM-L-6-v2` |
| Vector store | Chroma |
| Rate limiting | Redis (local Redis or Upstash), in-memory fallback if Redis is unavailable |
| Accounts | bcrypt + JWT; roles are loaded from the database |
| Input privacy | Presidio with `en_core_web_sm` on user input only |

`MAX_OUTPUT_TOKENS` defaults to 1024 to leave room for the reasoning model's
internal reasoning as well as a visible answer. This is a configuration choice,
not a claim of live-provider validation; see limitations below.

## Architecture

```text
Browser (Next.js)
  ├─ login/signup, health/ready and feedback ───────────────┐
  └─ JWT-authenticated chat stream (SSE) ───────────────────┤
                                                           ▼
                                                   FastAPI backend
                                      auth + rate limits ──┤
                                                           │
                           user input → Presidio PII redaction
                                      → prompt-injection check
                                      → optional query rewrite (off by default)
                                      → embed query → Chroma similarity search
                                                        (role ACL filter before search)
                                      → cross-encoder rerank
                                      → Groq generation with retrieved context
                                      → citation/confidence checks
                                      → optional hallucination check → response
```

Accounts and roles are stored through SQLAlchemy; chat conversations are not
persisted. Roles are reloaded from the database for chat requests. Feedback is
audit-logged. Presidio is applied to user input, including submitted user turns
in conversation history, not to retrieved documents.

## Quick start

### Windows PowerShell

```powershell
Copy-Item .env.example .env
# Set JWT_SECRET_KEY (32+ random characters) and GROQ_API_KEY in .env.
docker compose up --build -d
docker compose logs --tail 50 api
# Once /ready responds, seed data if the startup auto-ingest did not run:
docker compose exec api python -m scripts.ingest_data
```

In another terminal:

```powershell
Set-Location frontend
Copy-Item .env.example .env.local
npm install
npm run dev
```

Optional: set `ADMIN_EMAIL` and `ADMIN_PASSWORD` in `.env` before starting the
API to seed an admin. Alternatively run
`docker compose exec api python -m scripts.create_admin`.

### Linux and macOS

```sh
cp .env.example .env
# Set JWT_SECRET_KEY (32+ random characters) and GROQ_API_KEY in .env.
docker compose up --build -d
docker compose logs --tail 50 api
docker compose exec api python -m scripts.ingest_data
```

In another terminal:

```sh
cd frontend
cp .env.example .env.local
npm install
npm run dev
```

Configure `ADMIN_EMAIL` and `ADMIN_PASSWORD` before starting to seed an admin,
or run `docker compose exec api python -m scripts.create_admin`. Startup
auto-ingests bundled data when the Chroma collection is empty. To rebuild the
index, run `docker compose exec api python -m scripts.reingest`.

For non-Docker backend development, create/activate a virtual environment,
install `requirements.txt`, install spaCy's configured model, and start with
`uvicorn app.main:app --reload --port 8000`. Start a Redis instance separately.
The frontend's local `API_URL` rewrite points at `http://localhost:8000`.

When using that local virtual environment instead of the container, run these
commands from the repository root:

```sh
python -m scripts.ingest_data
python -m scripts.reingest
python -m scripts.create_admin
```

## Environment variables

Set backend variables in root `.env` (or the backend host). Blank values in
`.env.example` are placeholders, not credentials.

| Variable(s) | Required? | Purpose |
|---|---|---|
| `JWT_SECRET_KEY` | Yes | Random secret, at least 32 characters |
| `LLM_PROVIDER`, `GROQ_API_KEY` | Yes for default Groq provider | Provider and Groq credential; other provider keys are needed only when selected |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY` | Optional | Credentials for the corresponding provider |
| `APP_NAME`, `APP_ENV`, `LOG_LEVEL`, `PORT` | Optional | Service identity, environment, logging, bind port |
| `OPENAI_EMBEDDING_MODEL`, `OPENAI_CHAT_MODEL`, `ANTHROPIC_MODEL`, `GEMINI_MODEL`, `GEMINI_EMBEDDING_MODEL`, `OPENROUTER_MODEL`, `OPENROUTER_BASE_URL`, `GROQ_MODEL` | Optional | Provider model settings |
| `FRONTEND_ORIGINS` | Required in production | Comma-separated allowed browser origins; no `*` |
| `ALLOW_NETLIFY_DEPLOY_PREVIEWS`, `NETLIFY_SITE_NAME` | Optional | Explicit opt-in for strict previews of one Netlify site |
| `REDIS_URL` | Required in production | Redis connection URL; use the Upstash TLS URL |
| `RATE_LIMIT_CHAT_PER_MINUTE`, `RATE_LIMIT_AUTH_PER_MINUTE` | Optional | Request limits |
| `DATABASE_URL` | Optional | SQLAlchemy URL; SQLite by default, PostgreSQL supported |
| `JWT_ALGORITHM`, `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` | Optional | Token configuration |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | Optional pair | Seed admin at startup; never log the password |
| `DEMO_USER_EMAIL`, `DEMO_USER_PASSWORD` | Optional pair | Seed one non-admin demo user at startup |
| `EMBEDDING_PROVIDER`, `FASTEMBED_MODEL`, `HUGGINGFACE_API_KEY`, `HUGGINGFACE_EMBEDDING_MODEL`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL` | Optional | Embedding provider configuration |
| `VECTOR_DB`, `CHROMA_PERSIST_DIR`, `CHROMA_COLLECTION`, `PINECONE_API_KEY`, `PINECONE_ENVIRONMENT`, `PINECONE_INDEX_NAME`, `DATA_DIR` | Optional | Vector storage and input corpus |
| `RETRIEVAL_TOP_K`, `RERANK_TOP_N`, `MAX_CONTEXT_CHUNKS`, `RERANKER_MODEL`, `RERANKER_LOCAL_FILES_ONLY` | Optional | Retrieval and reranking |
| `LLM_TIMEOUT_SECONDS`, `RETRIEVAL_TIMEOUT_SECONDS`, `MAX_OUTPUT_TOKENS`, `MAX_CONVERSATION_TURNS`, `MAX_HISTORY_MESSAGE_CHARS`, `MAX_UPLOAD_BYTES`, `MAX_WEBHOOK_BYTES` | Optional | Generation and request bounds |
| `ENABLE_PII_REDACTION`, `ENABLE_PROMPT_INJECTION_CHECK`, `ENABLE_QUERY_REWRITING`, `ENABLE_HALLUCINATION_CHECK`, `CONFIDENCE_THRESHOLD`, `SPACY_MODEL` | Optional | Safety, query, confidence and Presidio settings |
| `LANGCHAIN_TRACING_V2`, `LANGCHAIN_API_KEY`, `LANGCHAIN_PROJECT`, `INGEST_BATCH_SIZE`, `INGEST_WEBHOOK_SECRET` | Optional | Tracing and ingestion |

The calibrated confidence threshold is `0.01028770`; it is not a target to
retune during deployment. Frontend variables are in
[`frontend/.env.example`](frontend/.env.example):

| Variable | Required? | Purpose |
|---|---|---|
| `NEXT_PUBLIC_API_URL` | Yes in production | Full HTTPS backend URL, no trailing slash; embedded at build time, so changes require redeployment |
| `API_URL` | Local development only | Backend target for local Next.js rewrites; production calls the backend directly |

## Deployment

```text
Browser ── HTTPS ──► Netlify (Next.js frontend)
   │                         │
   └──────── direct HTTPS ───┴──► Backend host (FastAPI, 2 GB RAM target)
                                      ├── Upstash Redis (TLS)
                                      ├── SQL database (SQLite disk or PostgreSQL)
                                      └── Chroma (persistent disk or rebuilt index)
```

**Netlify hosts only the frontend. It cannot host this backend:** the backend
keeps the reranker, embedding model and Presidio in memory (about 600 MB idle,
with a 2 GB plan recommended). The browser calls the HTTPS backend directly
using `NEXT_PUBLIC_API_URL`. Production must not route streamed answers through
Netlify proxy rewrites, which can time out at 26 seconds and interrupt SSE.

1. Create an Upstash Redis database and set its `rediss://` connection URL as
   `REDIS_URL` on the backend host.
2. Deploy the API from the repository's Dockerfile on a separate host. Options
   include a Render 2 GB plan (see [Render's current pricing page](https://render.com/pricing); the free
   512 MB plan is too small), a small VPS using `docker-compose.prod.yml` with
   an HTTPS reverse proxy such as Caddy, a Hugging Face Docker Space on a paid
   plan, or an Oracle Cloud Always Free Arm VM. A local backend exposed through
   a secure tunnel can be used for demos. Check each host's current limits and
   availability.
3. Configure the backend environment: `APP_ENV=production`,
   `LLM_PROVIDER=groq`, `GROQ_API_KEY`, `GROQ_MODEL=openai/gpt-oss-20b`,
   `JWT_SECRET_KEY`, `REDIS_URL`, and `FRONTEND_ORIGINS` containing the exact
   Netlify site origin. Configure optional admin/demo seeds if desired. Serve
   the API over HTTPS; an HTTPS Netlify page cannot call an HTTP API.
4. Import the repository in Netlify. Set the base directory to `frontend`
   (also declared in `netlify.toml`); the build runs `npm run build` on Node 20.
   Netlify's OpenNext adapter handles the deployment output; no publish
   directory is configured.
5. In Netlify build environment settings, set `NEXT_PUBLIC_API_URL` to the
   complete HTTPS backend URL without a trailing slash. Set `API_URL` to that
   URL as well if desired for local/preview configuration; production direct
   browser requests do not depend on rewrites. `NEXT_PUBLIC_API_URL` is baked
   in during build, so redeploy after changing it.
6. Redeploy and test signup/login, `/health`, `/ready`, and a full streamed chat
   response. Confirm browser devtools show direct HTTPS requests to the backend
   and that CORS permits only the configured site. Deploy previews are denied
   unless `ALLOW_NETLIFY_DEPLOY_PREVIEWS=true` and the matching
   `NETLIFY_SITE_NAME` are explicitly set.

SQLite user accounts are lost when a host replaces an ephemeral filesystem.
Use a persistent disk for SQLite or set `DATABASE_URL` to PostgreSQL; the
project's SQLAlchemy setup supports PostgreSQL through the included psycopg
driver. Chroma also needs persistent storage or startup re-ingestion. Redis
outages fall back to per-process in-memory rate counters, which are not shared
between instances.

## API and security

Useful unauthenticated endpoints: `GET /health`, `GET /ready`,
`POST /api/v1/signup`, `POST /api/v1/login`. Authenticated endpoints include
`POST /api/v1/chat/stream` (SSE), `POST /api/v1/chat`, and
`POST /api/v1/feedback`. Ingestion is admin-protected; no token-minting or
arbitrary-directory ingestion route is exposed.

Implemented: JWT authentication, bcrypt password hashes, database-derived
roles, ACL filtering before retrieval, input PII redaction, prompt-injection
checks, rate limits, upload limits, and audit events. Not implemented: formal
compliance certification, a complete compliance program, encrypted database
files by application-level configuration, or enterprise identity management.
**HIPAA-inspired design, not certified.** Do not submit real patient data.

## Evaluation

Retrieval-only results from the measured 30-question golden-set run, with
fastembed and the cross-encoder reranker:

| Metric | Measured value |
|---|---:|
| Recall@10 | 0.9667 |
| MRR | 0.7167 |

These are retrieval metrics only, not end-to-end answer-quality measurements.

## Troubleshooting

- **Docker Desktop not running:** start Docker Desktop and wait for the engine
  before running `docker compose`.
- **Empty reply while models load:** wait for `GET /ready` to return
  `{"ready":true}` before sending requests.
- **Groq model not found:** verify `GROQ_MODEL` using
  `GET https://api.groq.com/openai/v1/models`; the API returns a specific
  “model unavailable” error when Groq reports a missing model.
- **Low-confidence fallback for a valid question:** check retrieved sources
  and roles, and re-ingest after changing the corpus or embedding model. The
  calibrated threshold may still abstain on a valid query.
- **401 after leaving the app open:** access JWTs expire; sign in again.
- **CORS error on Netlify:** add the exact Netlify origin to backend
  `FRONTEND_ORIGINS`, including the scheme and no path, then restart/redeploy.
- **Mixed-content error:** the backend URL must use HTTPS when the frontend is
  served over HTTPS.
- **Changed `NEXT_PUBLIC_API_URL` but requests still go to the old host:**
  redeploy the frontend; the value is embedded at build time.
- **Database accounts disappear after redeploy:** the default SQLite file is
  on ephemeral storage; configure persistent storage or PostgreSQL.

## Limitations and future work

The included corpus is small and synthetic; it is not medical advice. CPU model
loading and reranking increase cold-start time and memory use. A 1024-token
generation budget has not been validated against live Groq completions in this
repository task. Future work includes live end-to-end evaluation, managed
database/vector-store options, persistent feedback analytics, and improved
operational monitoring.

## Repository hygiene

Suggested GitHub description: **Portfolio RAG chatbot with FastAPI, Next.js,
Chroma and Groq.**

Suggested topics: `rag`, `fastapi`, `nextjs`, `chromadb`, `groq`, `llm`.
