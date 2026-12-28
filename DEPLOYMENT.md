# Deployment guide

PDFChat ships as two services (FastAPI API + Next.js web) with optional PostgreSQL/pgvector, Redis, S3-compatible storage, SMTP, and OpenAI-compatible AI providers.

## Docker Compose (recommended)

1. Create a `.env` file next to `docker-compose.yml`:

```dotenv
SECRET_KEY=replace-with-a-long-random-string
POSTGRES_PASSWORD=replace-with-a-strong-db-password
FRONTEND_URL=https://pdfchat.example.com
COOKIE_SECURE=true
METRICS_TOKEN=replace-with-a-scrape-token
```

> **HTTPS vs local HTTP testing:** `docker-compose.yml` defaults to `ENVIRONMENT=production` and `COOKIE_SECURE=true` (which `backend/app/core/config.py` requires in production behind HTTPS). If you want to test `docker compose up` locally over plain HTTP at `http://localhost:3000`, set `ENVIRONMENT=development`, `COOKIE_SECURE=false`, and `FRONTEND_URL=http://localhost:3000` in `.env`.

2. Start the stack:

```bash
docker compose up -d --build
```

This launches:

| Service | Port | Notes |
| --- | --- | --- |
| `web` | 3000 | Next.js frontend; proxies `/api/*` to `api` |
| `api` | 8000 | FastAPI; runs Alembic migrations on startup |
| `db` | internal | PostgreSQL 16 + pgvector |
| `redis` | internal | Shared rate limiter + ingestion queue (`INGESTION_MODE=redis`) |

3. Verify:

```bash
curl -fsS http://localhost:8000/health
curl -fsS http://localhost:8000/metrics
```

The API uses the `pgvector/pgvector:pg16` image so `Vector` columns work out of the box. On first boot, Alembic upgrades the database to `head` (including the baseline, admin core, and platform-feature migrations).

### Health & observability

- `GET /health` — database, storage, AI mode, OCR availability (`ocr_enabled` is true only when Tesseract + `pytesseract` work or a vision OCR model is configured).
- `GET /metrics` — Prometheus text exposition (request counts, durations, 5xx totals). Protect it with `METRICS_TOKEN`: send `Authorization: Bearer <token>` or `?token=<token>`.
- Every response includes `X-Request-ID`. Set `LOG_JSON=true` for structured JSON logs suitable for Loki/CloudWatch.
- **Admin → RAG Engine & Audit** shows database/storage/embedding diagnostics, OCR status with **Test OCR**, and platform switches (maintenance mode, open registration, invite-only).

### Background ingestion

- Default `INGESTION_MODE=thread` runs jobs in a process thread pool (`INGESTION_WORKERS=2`).
- `INGESTION_MODE=redis` requires `REDIS_URL`; API instances push job ids to the Redis list `pdfchat:ingestion:queue` and an in-process worker consumes them. Password-protected PDFs are still unlocked directly in the API process.

### Email / SMTP

Set `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM`, and `SMTP_TLS=true` (or configure them at runtime in Admin Console → AI & RAG → Providers). When SMTP is configured, password resets and verification links are emailed instead of returned in API responses.

### Reverse proxy / TLS

Terminate TLS at nginx/Caddy/Traefik in front of `web`, and optionally expose only `/api` to the API. In production:

- Set `COOKIE_SECURE=true`
- Set `CORS_ORIGINS` to the exact public origin
- Set `FRONTEND_URL` at the public https origin
- Set `TRUST_PROXY_HEADERS=true` only when a trusted reverse proxy sets `X-Forwarded-For`; restrict which peers are trusted with `TRUSTED_PROXY_CIDRS` (default: loopback/private ranges) and `TRUSTED_PROXY_HOPS` (default 1). Forwarding headers are ignored unless the direct peer matches a trusted CIDR.
- Admin impersonation (`ADMIN_IMPERSONATION_ENABLED`) is disabled by default and is not exposed in the isolated Admin Console UI; it is only usable when the main app and admin console share a cookie origin.
- Multi-instance API deployments should set `REDIS_URL` for shared rate limits, ingestion queue, and cross-replica SSE event fan-out. Retrieval cache is per-instance and re-checks document access on every cache hit.
- Optional Firebase Authentication scaffold: see `docs/FIREBASE_AUTH_SETUP.md`
- If the API is exposed directly, route `/api/*` to `http://api:8000/*` or configure `API_PROXY_TARGET`
- Next.js rewrites are baked at build time: pass `API_PROXY_TARGET` as a Docker build argument (`--build-arg API_PROXY_TARGET=https://api.example.com`), not only as a runtime env var
- Long LLM/generation responses: the Next proxy timeout is 120 s; keep worker/reverse-proxy timeouts at or above that and test the Cloudflare/vinext deployment path with your provider latency
- Metrics are collected in-process per API worker: if you run multiple API instances/replicas, scrape each instance (or aggregate in Prometheus) rather than expecting one shared counter
- Email verification: when `SMTP_HOST` is configured, new password accounts must verify their email before using workspace APIs; allow `/auth/verify-email/request` and account routes through any upstream proxy
- Privacy and Terms pages (`/privacy`, `/terms`) are templates and should be reviewed by the deployment operator before public launch

### Backups

- PostgreSQL: `pg_dump -Fc -U pdfchat pdfchat > backup.dump`
- Restore: `pg_restore --clean --if-exists -U pdfchat -d pdfchat backup.dump`
- Uploaded files: back up the `apidata` volume when using local storage, or use `STORAGE_BACKEND=s3` with versioned buckets.
- Runtime admin settings (including encrypted AI/SMTP secrets) live in `system_settings` in the database; `SECRET_KEY` is required to decrypt them, so store it securely alongside backups.
- Recommended retention: daily database + uploads backups for at least 14 days, plus a monthly archive and a periodic restore test. Keep `SECRET_KEY` in a separate secret manager from database backups.
- SQLite local installs: stop the API briefly and copy `DATA_DIR/pdfchat.db` (plus the `uploads/` directory), or use SQLite's online backup API.

### Optional AI providers

Set `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL`, `EMBEDDING_BASE_URL`, `EMBEDDING_API_KEY`, `EMBEDDING_MODEL`, and optionally `OCR_BASE_URL`/`OCR_API_KEY`/`OCR_MODEL`. The API works without any provider keys using local hash embeddings and extractive generation. Runtime changes in Admin Console take effect without a restart.

For optional neural local embeddings/reranker, install `sentence-transformers` in the API image and set `EMBEDDING_BACKEND=local_model` with `LOCAL_EMBEDDING_MODEL`, or `RERANKER_ENABLED=true` with `RERANKER_MODEL`.

### OCR for scanned PDFs

Image-only PDF pages are detected during parsing and OCR'd automatically when an engine is available:

- **Local Tesseract** — install the `tesseract` binary (`brew install tesseract` on macOS, `apt-get install tesseract-ocr` on Debian/Ubuntu). The Docker image already installs it, and `pytesseract` + Pillow are in `requirements.txt`. No environment variables are needed; local Tesseract runs with no page cap.
- **Vision model** — set `OCR_MODEL` to a vision-capable OpenAI-compatible model. `OCR_BASE_URL`/`OCR_API_KEY` default to the `LLM_*` endpoint/key (then `EMBEDDING_*`) when left empty. Vision OCR runs at most 30 pages per document and skips the rest.

`GET /health` reports `ocr_enabled`, and **Admin → RAG Engine & Audit** shows the OCR status with a **Test OCR** button. If neither engine is usable, scanned PDFs fail with a clear message instead of indexing empty text.

### NVIDIA NIM chat model (LLM)

The chat generator uses the OpenAI-compatible protocol, so NVIDIA NIM works with the standard `LLM_*` variables:

```dotenv
LLM_BASE_URL=https://integrate.api.nvidia.com/v1
LLM_API_KEY=nvapi-xxxxxxxxxxxxxxxx
LLM_MODEL=<chat-model-id>
```

Use the same key for embeddings and reranker if you want all three stages on NIM. Model availability changes — list current IDs from `GET <base>/v1/models` and use one your account can access (retired models return 410). Run **Admin → AI & Plans → Test llm** after configuring; it makes a real minimal chat-completion call and reports latency or a redacted error. If the provider fails or streams partially, the API falls back to the local extractive answer instead of failing the chat.

Workflow reference:

```
Upload PDF -> parse/chunk -> embed chunks (NIM embeddings) -> vector DB (SQLite or Postgres/pgvector)
  -> query -> hybrid retrieve (dense + keyword RRF) -> optional NIM reranker
  -> NIM chat completion (streamed SSE, grounded prompt) -> cited response
```

### Redis (optional)

Redis is optional locally and recommended for production or multiple API workers. With `REDIS_URL` set, `INGESTION_MODE=redis` puts indexing jobs on `pdfchat:ingestion:queue`. Jobs are persisted in the database, and interrupted documents are re-queued on startup. If Redis is unreachable, the API falls back to its thread pool.

When `REDIS_URL` is configured, Redis also backs the shared sliding-window rate limiter and a 7-day cache for provider query embeddings (`pdfchat:embed:query:...`), keyed by model spec and query hash. The in-process LRU cache still works when Redis is down.

Local enablement:

```bash
redis-server --daemonize yes            # or: brew services start redis
export REDIS_URL=redis://127.0.0.1:6379/0
export INGESTION_MODE=redis
```

Docker Compose already sets `REDIS_URL` and `INGESTION_MODE=redis`.

### NVIDIA NIM embeddings and reranker

NIM exposes an OpenAI-compatible `/v1/embeddings` API, so the existing provider embedder can use it. Retrieval-tuned embedding models are commonly asymmetric: documents must be embedded as `passage` and queries as `query`. Set `EMBEDDING_INPUT_TYPE=true` and, for models with a token limit, `EMBEDDING_TRUNCATE=END`:

```dotenv
EMBEDDING_BASE_URL=https://integrate.api.nvidia.com/v1
EMBEDDING_API_KEY=nvapi-xxxxxxxxxxxxxxxx
EMBEDDING_MODEL=<embedding-model-id>
EMBEDDING_DIM=<native-output-dimension>
EMBEDDING_INPUT_TYPE=true
EMBEDDING_TRUNCATE=END
```

Model IDs, dimensions and token limits depend on the hosted catalog and your account — list them from `GET <base>/v1/models`. Set `EMBEDDING_DIM` to the model's native dimension and keep `CHUNK_TARGET_TOKENS` within its input limit (or rely on `EMBEDDING_TRUNCATE=END`). Self-hosted NIM uses `EMBEDDING_BASE_URL=http://<host>:8000/v1` with any non-empty `EMBEDDING_API_KEY`.

Notes:
- `EMBEDDING_DIM` must match the model's native dimension. Larger model output than `EMBEDDING_DIM` is rejected instead of truncated; smaller output is zero-padded. On PostgreSQL the `document_chunks.embedding` column dimension is fixed at migration time.
- Changing the embedding model, dimension, input-type or truncate flags changes the provider `model_id` spec, so existing chunks become stale. Open **Admin Console → RAG Engine → Reindex stale documents** (`POST /api/v1/admin/embeddings/reindex-stale`) to re-queue them.
- To resize an existing PostgreSQL vector column after changing `EMBEDDING_DIM`, run:

  ```bash
  cd backend
  .venv/bin/python scripts/reembed_with_new_dimension.py --dimension 1024 --dry-run
  .venv/bin/python scripts/reembed_with_new_dimension.py --dimension 1024
  ```

  Then set `EMBEDDING_DIM=1024`, restart the API and click **Reindex stale documents**. SQLite needs no column migration.
- Use **Test embedding** (Admin → AI & Plans or RAG Engine) to make a real probe call; it reports the native dimension, latency and any mismatch.

Reranking uses the NIM `/v1/ranking` endpoint when `RERANKER_BACKEND=provider`:

```dotenv
RERANKER_ENABLED=true
RERANKER_BACKEND=provider
RERANKER_BASE_URL=https://integrate.api.nvidia.com/v1
RERANKER_API_KEY=nvapi-xxxxxxxxxxxxxxxx
RERANKER_MODEL=<reranker-model-id>
```

Set `RERANKER_BASE_URL` to the NIM base (`.../v1`) and the API calls `<base>/v1/ranking`, or pass a full `/ranking` / `/reranking` URL. Reranker failures fall back to the fused order. The API key is stored encrypted if edited at runtime. Hosted NIM receives document text; review your provider data policy before use.

### Retrieval evaluation

`backend/scripts/eval_rag.py` scores retrieval against a golden JSONL dataset in a temporary SQLite database (no production data touched):

```bash
cd backend
.venv/bin/python scripts/eval_rag.py --docs ./fixtures/pdfs --dataset ./rag_eval.jsonl --k 5 --min-recall 0.8
```

Each JSONL line: `{"query": "...", "expected_document": "file.pdf", "expected_keywords": ["..."], "should_refuse": false}` (or `{"query": "...", "should_refuse": true}`). It prints Recall@k, MRR, nDCG@k and refusal accuracy, plus a per-query breakdown.

## Manual / bare-metal

```bash
# API
cd backend
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
alembic upgrade head   # run.py also migrates on startup
python run.py

# Web
cd ../frontend
npm ci
npm run build
npm start
```

Set environment variables in `backend/.env` and `frontend/.env.local` as needed.

## Cloudflare Workers + GitHub Actions CI/CD

### Target Cloudflare Account (`pdfchatbot5@gmail.com`)

| Resource | Value | Current Status |
| --- | --- | --- |
| Account email | `pdfchatbot5@gmail.com` | Connected |
| Account ID | `3aec49d60618642ca051ae6b64d7731d` | Set as GitHub repo variable `CLOUDFLARE_ACCOUNT_ID` |
| `workers.dev` subdomain | `pdfchatbot5` | Registered |
| Frontend Worker URL | `https://pdf-chatbot-web.pdfchatbot5.workers.dev` | Ready for deploy once `CLOUDFLARE_API_TOKEN` (+ backend URL) is set |
| Cloudflare Containers (backend) | `backend/Dockerfile` | Requires **Workers Paid** plan (Free plan returns HTTP 401) |
| Cloudflare R2 (PDF storage) | S3-compatible (`STORAGE_BACKEND=s3`) | Requires enabling R2 in Cloudflare Dashboard (currently HTTP 403 `10042`) |

### Why backend cannot run as a standard Free-tier Worker

The FastAPI backend (`backend/`) depends on native C/system binaries (`pymupdf`, `tesseract-ocr`, `argon2-cffi`, `pillow`, `psycopg[binary]`, `reportlab`) plus persistent PostgreSQL + pgvector storage and file storage. Cloudflare Python Workers only support pure Python / PyEmscripten wheels.

To run **all components on Cloudflare**:
1. Upgrade `pdfchatbot5@gmail.com` to **Workers Paid** (unlocks **Cloudflare Containers** for `backend/Dockerfile`).
2. Enable **R2** in the Cloudflare Dashboard, create a bucket (e.g. `pdfchat-uploads`), generate an R2 S3 API token, and configure the backend with:
   - `STORAGE_BACKEND=s3`
   - `S3_ENDPOINT_URL=https://3aec49d60618642ca051ae6b64d7731d.r2.cloudflarestorage.com`
   - `S3_REGION=auto`
   - `S3_BUCKET=pdfchat-uploads`
   - `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` (stored as secrets, never committed)
3. Connect a persistent **PostgreSQL 16 + pgvector** database (container disk is ephemeral; e.g., Neon, Supabase, or self-hosted Postgres with **Hyperdrive** in front if desired) and set `DATABASE_URL`.
4. Deploy `backend/Dockerfile` in Cloudflare Containers behind a Worker route (e.g. `https://pdf-chatbot-api.pdfchatbot5.workers.dev`), then set `API_PROXY_TARGET` to that HTTPS URL.

### Local Cloudflare commands

```bash
cd frontend
npx cf auth login          # sign in as pdfchatbot5@gmail.com
npm run copy-pdf-worker
npm run build:vinext
npm run deploy:vinext
```

### GitHub Actions CI/CD (`.github/workflows/ci-cd.yml`)

Repository target: `iompatel/pdf-chatbot` (`main` branch).

Every push / pull request to `main` runs:
1. `backend-tests` — Python 3.12 + PostgreSQL 16 (`pgvector/pgvector:pg16`) + `pytest` + fresh SQLite & PostgreSQL migration smoke tests
2. `backend-docker` — verifies `backend/Dockerfile` builds cleanly with Buildx cache (ready for Cloudflare Containers)
3. `frontend-checks` — Node 24 + `npm ci` + `npx cf workers types` + `npm run typecheck` + `npm audit --omit=dev --audit-level=high` + `npm run copy-pdf-worker` + `npm run build:vinext`
4. `deploy-cloudflare` — on push to `main` (or manual `workflow_dispatch`), runs `npm run copy-pdf-worker && npm run deploy:vinext` and smoke-checks `https://pdf-chatbot-web.pdfchatbot5.workers.dev`.

### Complete GitHub Actions Variables & Secrets

Set non-secret values as **Variables** and sensitive values as **Secrets** in `iompatel/pdf-chatbot` → **Settings → Secrets and variables → Actions** (or via `gh variable set` / `gh secret set`).

| Name | Type | Required | Purpose / Value |
| --- | --- | --- | --- |
| `CLOUDFLARE_ACCOUNT_ID` | Variable (or Secret) | Yes | `3aec49d60618642ca051ae6b64d7731d` |
| `FRONTEND_URL` | Variable | Yes | `https://pdf-chatbot-web.pdfchatbot5.workers.dev` |
| `CLOUDFLARE_API_TOKEN` | **Secret** | Yes | Create in Cloudflare Dashboard (`pdfchatbot5@gmail.com`) → API Tokens with **Workers Scripts: Edit**, **Account Settings: Read**, **Workers Observability: Edit** |
| `API_PROXY_TARGET` | Variable (or Secret) | Yes (or override on manual dispatch) | Public HTTPS URL of your deployed FastAPI backend (e.g. `https://pdf-chatbot-api.pdfchatbot5.workers.dev`) |
| `NEXT_PUBLIC_FIREBASE_API_KEY` | Variable (or Secret) | Optional | Firebase Web App `apiKey` |
| `NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN` | Variable | Optional | `<project-id>.firebaseapp.com` |
| `NEXT_PUBLIC_FIREBASE_PROJECT_ID` | Variable | Optional | New Firebase project ID under `pdfchatbot5@gmail.com` |
| `NEXT_PUBLIC_FIREBASE_STORAGE_BUCKET` | Variable | Optional | `<project-id>.firebasestorage.app` |
| `NEXT_PUBLIC_FIREBASE_MESSAGING_SENDER_ID` | Variable | Optional | Firebase Web App `messagingSenderId` |
| `NEXT_PUBLIC_FIREBASE_APP_ID` | Variable | Optional | Firebase Web App `appId` |

Quick CLI setup (run locally — never paste secrets into chat):

```bash
gh secret set CLOUDFLARE_API_TOKEN -R iompatel/pdf-chatbot
gh variable set API_PROXY_TARGET -R iompatel/pdf-chatbot --body "https://YOUR-BACKEND-URL"
```

### Complete Backend Production Environment Variables

Configure these in your backend host / Cloudflare Container runtime secrets (never commit real values):

| Name | Required | Example / Notes |
| --- | --- | --- |
| `ENVIRONMENT` | Yes | `production` |
| `SECRET_KEY` | Yes | 32+ random bytes (`openssl rand -hex 32`) |
| `DATABASE_URL` | Yes | `postgresql+psycopg://USER:PASS@HOST:5432/DB?sslmode=require` |
| `FRONTEND_URL` | Yes | `https://pdf-chatbot-web.pdfchatbot5.workers.dev` |
| `CORS_ORIGINS` | Yes | `https://pdf-chatbot-web.pdfchatbot5.workers.dev` |
| `COOKIE_SECURE` | Yes | `true` |
| `TRUST_PROXY_HEADERS` | Yes | `true` |
| `METRICS_TOKEN` | Recommended | Random scrape token |
| `STORAGE_BACKEND` | Yes (for Containers) | `s3` |
| `S3_ENDPOINT_URL` | Yes (for R2) | `https://3aec49d60618642ca051ae6b64d7731d.r2.cloudflarestorage.com` |
| `S3_REGION` | Yes (for R2) | `auto` |
| `S3_BUCKET` | Yes (for R2) | `pdfchat-uploads` |
| `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` | Yes (for R2) | R2 S3 API token credentials (secret) |
| `REDIS_URL` / `INGESTION_MODE` | Optional | `redis://...` and `redis` (defaults to `thread`) |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | Optional | e.g. NVIDIA NIM `https://integrate.api.nvidia.com/v1` |
| `EMBEDDING_BACKEND` / `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` / `EMBEDDING_MODEL` / `EMBEDDING_DIM` | Optional | Match native output dimension |
| `RERANKER_ENABLED` / `RERANKER_BACKEND` / `RERANKER_BASE_URL` / `RERANKER_API_KEY` / `RERANKER_MODEL` | Optional | Optional reranker |
| `OCR_BASE_URL` / `OCR_API_KEY` / `OCR_MODEL` | Optional | Local Tesseract is built into `backend/Dockerfile` |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASSWORD` / `SMTP_FROM` / `SMTP_TLS` | Optional | Enables emailed verification/reset links |
| `FIREBASE_PROJECT_ID` | Optional | Same project ID created under `pdfchatbot5@gmail.com` |

### Firebase Setup (`pdfchatbot5@gmail.com`)

1. Run locally and sign in with **`pdfchatbot5@gmail.com`**:
   ```bash
   npx -y firebase-tools@latest login
   ```
2. Create a new Firebase project (or create it in [Firebase Console](https://console.firebase.google.com/) signed in as `pdfchatbot5@gmail.com`):
   - Enable **Authentication → Sign-in method → Google** (support email: `pdfchatbot5@gmail.com`).
   - Add **Authorized domain**: `pdf-chatbot-web.pdfchatbot5.workers.dev` (domain only, no `https://`).
   - Register a **Web app** (`pdf-chatbot-web`) and copy its 6 non-secret config values into `frontend/.env.local` and GitHub repository variables (`NEXT_PUBLIC_FIREBASE_*`).
   - Set `FIREBASE_PROJECT_ID` in `backend/.env` and backend production env vars.
   - Update `.firebaserc` (`default`) and `firebase.json` (`authorizedDomains` / `authorizedRedirectUris`) with your new project ID.

## Tests

```bash
cd backend && .venv/bin/python -m pytest
cd frontend && npm run typecheck && npm run build
```
