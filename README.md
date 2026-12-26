# PDF Chatbot — local-first RAG workspace for PDFs

A self-hosted retrieval-augmented generation (RAG) app for PDFs and other documents. Upload files, ask questions, and get answers with page citations. It also builds Q&A banks, quizzes, and flashcards from the same documents.

It runs without API keys: local embeddings and extractive answers work on your machine. You can connect an OpenAI-compatible provider such as NVIDIA NIM for richer answers and semantic embeddings.

## Features

- **Library & collections** — upload PDFs, watch ingestion progress, preview documents, group them into collections.
- **Grounded chat (SSE streaming)** — hybrid retrieval (local dense embeddings + BM25 keyword search, reciprocal-rank fusion), inline page citations, and refusal when the evidence is missing.
- **Quiz generator** — 5–30 questions, Easy / Medium / Hard / Mixed difficulty, MCQ / True-False / Short-answer / Mixed formats, optional countdown timer, keyboard shortcuts, server-side grading, explanations with page citations, topic breakdown, "Save mistakes" to the notebook, retake and "Try similar quiz".
- **Saved notebook** — bookmark chat answers and quiz mistakes, tag and search them.
- **History & dashboard** — conversation history, storage usage and study stats.
- **Platform & admin suite** — Alembic migrations, RBAC (`user` / `moderator` / `admin` / `super_admin`), audit logs, user management, content moderation, ingestion jobs & storage hygiene, runtime AI/RAG settings, RAG playground, feedback triage, plans, feature flags, announcements, analytics, system health, Prometheus `/metrics`, JSON logs.
- **Study suite** — SM-2 spaced-repetition flashcards (generated from documents, notes, or missed quiz answers with Anki CSV export), quiz progress/resume, weak-area drills, study analytics, notes editor with Markdown/PDF/Anki export, slash-command prompt library, evidence confidence and "Why this answer?" grounding panel.
- **Document intelligence** — comparison matrix with cell citations and MD/CSV/PDF export, global scoped search, document summaries/insights/starter questions, bbox PDF highlights, multi-format upload (PDF, DOCX, PPTX, XLSX, TXT, MD, CSV), URL import with SSRF protection, document versions.
- **Collaboration & security** — share links with passwords/expiry/view counts, team workspaces with roles and invites, TOTP two-factor auth with recovery codes, email verification, SMTP reset/verification mail, API keys, signed webhooks, optional Redis rate limiting/ingestion queue.
- **iOS-inspired UI** — Tailwind CSS v4, motion animations, command palette (`⌘K`), responsive mobile tab bar.

## Tech stack

| Layer | Stack |
| --- | --- |
| Frontend | Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS v4, motion, react-pdf |
| Backend | FastAPI, SQLAlchemy 2, Alembic, SQLite (PostgreSQL + pgvector optional), PyMuPDF, argon2-cffi, PyJWT, optional Redis |
| Deployment | Docker Compose (web + api + PostgreSQL/pgvector + Redis) or Cloudflare Workers (`vinext`) for web, see [DEPLOYMENT.md](DEPLOYMENT.md) |
| Retrieval | Local dense embeddings + BM25 keyword search, reciprocal-rank fusion; optional OpenAI-compatible LLM / embeddings / reranker; optional Tesseract or vision-model OCR |

## Project structure

```
.
├── backend                  # FastAPI backend
│   ├── app
│   │   ├── api              # Route modules (auth, documents, conversations, quiz, saved, …)
│   │   ├── core             # Config, DB, security, middleware, storage, rate limiting
│   │   └── services         # Ingestion, retrieval, RAG, quiz generator, embeddings, export
│   ├── alembic              # Database migrations
│   ├── tests                # pytest suite
│   ├── data                 # Local SQLite DB + uploads (git-ignored, auto-created)
│   └── run.py               # Uvicorn entry point
├── frontend                 # Next.js frontend
│   └── src
│       ├── app              # Routes: (auth), (app)/dashboard, library, chat, quiz, saved, …
│       ├── components       # UI kit, layout, chat, quiz, pdf, collections
│       └── lib              # API client, types, formatting helpers
└── README.md
```

## Getting started

### Prerequisites

- Python 3.12+
- Node.js 24.12+ and npm (required by Firebase SDK and CI/Docker images)

### 1. Backend (API)

```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements.txt
python run.py
```

- API: <http://127.0.0.1:8000> · Swagger docs: <http://127.0.0.1:8000/docs>
- On first start the demo workspace is seeded automatically (sample PDFs, collections, conversations and a demo account).

### 2. Frontend (Web)

```bash
cd frontend
npm install
npm run dev
```

- App: <http://localhost:3000>
- `/api/*` is proxied to `http://127.0.0.1:8000` (override with `API_PROXY_TARGET`).

### Demo account

| Email | Password |
| --- | --- |
| `demo@pdfchat.app` | `Demo1234!` |

On the login page, click **Try the demo workspace** to sign in with this account.

## Configuration

Settings are read from environment variables or `.env` files at the repository root / `backend/.env`. Every setting has a sensible local default.

| Variable | Default | Purpose |
| --- | --- | --- |
| `ENVIRONMENT` | `development` | Set to `production` to disable demo seeding |
| `SECRET_KEY` | dev placeholder | JWT signing key — change in production |
| `DATABASE_URL` | SQLite `backend/data/pdfchat.db` | SQLAlchemy database URL |
| `DATA_DIR` | `backend/data` | Uploaded files and storage root |
| `CORS_ORIGINS` / `FRONTEND_URL` | `http://localhost:3000` | Frontend origin(s) |
| `SEED_DEMO_ON_STARTUP` | `true` | Seed the sample workspace on startup |
| `DEMO_EMAIL` / `DEMO_PASSWORD` | `demo@pdfchat.app` / `Demo1234!` | Demo account credentials |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | empty | Optional OpenAI-compatible chat model (empty = local extractive mode) |
| `EMBEDDING_BASE_URL` / `EMBEDDING_API_KEY` / `EMBEDDING_MODEL` | empty | Optional embeddings endpoint |
| `RERANKER_ENABLED` / `RERANKER_BACKEND` / `RERANKER_MODEL` | `false` / `local` / empty | Optional reranking (local cross-encoder or provider `/ranking` endpoint) |
| `OCR_BASE_URL` / `OCR_API_KEY` / `OCR_MODEL` | empty | Optional vision model for scanned PDFs (Tesseract is used when installed) |
| `REDIS_URL` / `INGESTION_MODE` | empty / `thread` | Optional shared rate limiter, ingestion queue and embedding cache (`INGESTION_MODE=redis`) |
| `STORAGE_BACKEND` | `local` | `local` or `s3` |
| `OAUTH_GOOGLE_CLIENT_ID` / `OAUTH_GOOGLE_CLIENT_SECRET` | empty | Optional Google OAuth |

## Frontend screens

The `frontend/` directory contains the Next.js UI backed by this repo's FastAPI API:
- Auth pages: login (password, Google OAuth, optional Firebase Google sign-in), signup with invite support, forgot/reset password, email verification.
- Workspace pages: dashboard, library (multi-format upload, processing polling, password-protected PDF unlock, OCR for scanned PDFs), chat (SSE streaming + PDF viewer + citations), global search, compare, All Q&A extraction, quiz, flashcards, study analytics, history, saved notes/share links, workspaces (incoming/outgoing invites, role management, document sharing), developer API keys/webhooks, settings (change password, 2FA/recovery codes, preferences, sessions, delete account).
- Admin console: overview, users & quotas (roles, limits), content moderation, ingestion jobs, AI & Plans (provider tests, feedback, templates, announcements, plans), RAG Playground (retrieval tuning), security/audit logs, and RAG Engine & Audit (system limits, storage/embedding diagnostics, OCR status + test, feature flags).

Firebase Authentication (including TOTP/recovery-code MFA challenges) is wired in code. See [docs/FIREBASE_AUTH_SETUP.md](docs/FIREBASE_AUTH_SETUP.md) for the keys it needs in `frontend/.env.local` and `backend/.env`, and replace the sample project placeholders in `.firebaserc` / `firebase.json` before deploying.

For Docker Compose, `docker-compose.yml` defaults to `ENVIRONMENT=production` with `COOKIE_SECURE=true` (HTTPS required); for local plain-HTTP testing at `http://localhost:3000`, set `ENVIRONMENT=development` and `COOKIE_SECURE=false` in `.env` (see [DEPLOYMENT.md](DEPLOYMENT.md)).

## Quiz generator

- Questions are **generated locally** from your indexed PDF chunks — no API key needed — and every question carries a source document + page citation.
- `mixed` format follows an exam-style split: roughly 50% multiple choice, 25% true/false and 25% short answer, interleaved so small documents still get a mix of types.
- Very short documents (one or two sentences) use a relaxed extraction pass — mining extra numbers, dates, proper nouns and key terms — so they still produce a few valid questions instead of none.
- Answers are graded **server-side** (one submission per attempt); the passing score is 70%.
- Optional timer: 1 minute per question; the quiz auto-submits when time runs out. Answers and the deadline are stored in `localStorage` so a page reload does not lose progress.
- **Save mistakes** writes a markdown review note to the Saved notebook with `quiz` and `mistakes` tags.

## Testing

```bash
# API test suite
cd backend
.venv/bin/python -m pytest -q -p no:cacheprovider --disable-warnings

# Frontend typecheck and build
cd frontend
npm run typecheck
npm run build
# Optional Cloudflare Workers (vinext) bundle check:
# npm run build:vinext
```

See [docs/PROJECT_SKILLS_AND_MCP.md](docs/PROJECT_SKILLS_AND_MCP.md) for project skills and MCP setup. For NVIDIA NIM, set `LLM_*`, `EMBEDDING_*`, and `RERANKER_*`. For Redis, set `REDIS_URL` and `INGESTION_MODE=redis` (shared queue, rate limits, and cache). Both are covered in [DEPLOYMENT.md](DEPLOYMENT.md).

## Known limitations

- Google OAuth requires `OAUTH_GOOGLE_CLIENT_ID` and `OAUTH_GOOGLE_CLIENT_SECRET`. Apple sign-in is a placeholder.
- The local quiz generator is extractive: distractors come from templates, and very small documents (a sentence or two) may yield fewer than the requested number of questions.
- OCR for scanned PDFs needs Tesseract + `pytesseract` installed locally (included in the Docker image) or `OCR_MODEL` configured with a vision-capable provider. Without either, scanned PDFs fail with a clear message and Admin → RAG Engine & Audit shows OCR unavailable. Vision-model OCR caps at 30 pages per document; local Tesseract has no cap.
