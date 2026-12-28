<div align="center">
  <img src="docs/assets/hero.svg" alt="PDF Chatbot — Grounded RAG Workspace" width="100%" />

  <br />
  <br />

  <p>
    <a href="https://pdfchatbot.dpdns.org"><img src="https://img.shields.io/badge/Live_App-pdfchatbot.dpdns.org-10b981?style=for-the-badge&logo=cloudflare&logoColor=white" alt="Live App" /></a>
    <a href="https://api.pdfchatbot.dpdns.org/health"><img src="https://img.shields.io/badge/API_Health-api.pdfchatbot.dpdns.org-06b6d4?style=for-the-badge&logo=fastapi&logoColor=white" alt="API Health" /></a>
    <a href="https://github.com/iompatel/pdf-chatbot/actions/workflows/ci-cd.yml"><img src="https://img.shields.io/github/actions/workflow/status/iompatel/pdf-chatbot/ci-cd.yml?branch=main&style=for-the-badge&label=CI%2FCD&logo=githubactions&logoColor=white" alt="CI/CD Status" /></a>
    <a href="https://github.com/iompatel/pdf-chatbot/actions/workflows/health-monitor.yml"><img src="https://img.shields.io/github/actions/workflow/status/iompatel/pdf-chatbot/health-monitor.yml?branch=main&style=for-the-badge&label=Monitor&logo=githubactions&logoColor=white" alt="Health Monitor" /></a>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-6366f1?style=for-the-badge" alt="MIT License" /></a>
  </p>

  <p>
    <img src="https://img.shields.io/badge/Next.js-16-000000?style=flat-square&logo=nextdotjs&logoColor=white" alt="Next.js 16" />
    <img src="https://img.shields.io/badge/React-19-149eca?style=flat-square&logo=react&logoColor=white" alt="React 19" />
    <img src="https://img.shields.io/badge/FastAPI-Python_3.12+-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
    <img src="https://img.shields.io/badge/PostgreSQL_18-pgvector-4169e1?style=flat-square&logo=postgresql&logoColor=white" alt="Neon PostgreSQL + pgvector" />
    <img src="https://img.shields.io/badge/Cloudflare_Workers-vinext-f38020?style=flat-square&logo=cloudflareworkers&logoColor=white" alt="Cloudflare Workers" />
    <img src="https://img.shields.io/badge/Storage-Backblaze_B2-e21e29?style=flat-square" alt="Backblaze B2" />
    <img src="https://img.shields.io/badge/Tests-245%2F245_Passing-10b981?style=flat-square&logo=pytest&logoColor=white" alt="Pytest Suite" />
  </p>

  <p>
    <a href="#-features">Features</a> ·
    <a href="#-architecture">Architecture</a> ·
    <a href="#-quick-start">Quick Start</a> ·
    <a href="#-configuration">Configuration</a> ·
    <a href="#-security--reliability">Security</a> ·
    <a href="#-contributors--credits">Credits</a> ·
    <a href="#-license">License</a>
  </p>
</div>

<img src="docs/assets/divider.svg" alt="" width="100%" />

## Overview

**PDF Chatbot** is a production-grade, **grounded Retrieval-Augmented Generation (RAG)** workspace for PDFs and office documents. Upload documents, ask questions, and receive streamed answers with **inline page citations** and refusal guardrails when evidence is missing — plus automated Q&A extraction, exam-style quizzes, SM-2 spaced-repetition flashcards, multi-document comparison matrices, and a **physically isolated 2FA Admin Console**.

It works **offline / local-first** with zero API keys (local hash embeddings + BM25 + extractive answers), and scales seamlessly to **Neon PostgreSQL 18 + pgvector**, **Backblaze B2**, **NVIDIA NIM / OpenAI-compatible LLMs**, **Firebase Auth (Email/Password + Google Sign-In)**, and **Cloudflare Workers**.

**Production URLs:** [Web App](https://pdfchatbot.dpdns.org) · [Isolated Admin Console](https://admin.pdfchatbot.dpdns.org) · [API Proxy Health](https://api.pdfchatbot.dpdns.org/health)

<img src="docs/assets/divider.svg" alt="" width="100%" />

## ✨ Features

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>📚 Library &amp; Real-Time Ingestion</h3>
      <ul>
        <li>Multi-format upload: <b>PDF, DOCX, PPTX, XLSX, TXT, MD, CSV</b></li>
        <li>Password-protected PDF unlock &amp; OCR (Tesseract or vision LLM)</li>
        <li>URL import with strict SSRF protection &amp; magic-byte validation</li>
        <li>Collections, document versions, bulk zip &amp; instant PDF preview</li>
        <li><b>Live SSE updates</b> — statuses flip to <i>Ready</i> without reloading</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>💬 Grounded RAG Chat &amp; Citations</h3>
      <ul>
        <li>Hybrid retrieval: dense vectors (<code>pgvector</code> / local) + <b>BM25</b> + <b>RRF</b></li>
        <li>Optional reranker, MMR diversity, table boost &amp; neighbor expansion</li>
        <li>SSE-streamed answers with <b>inline page citations</b> &amp; bbox highlights</li>
        <li>Evidence confidence &amp; <i>“Why this answer?”</i> grounding panel</li>
        <li>Strict refusal guardrail when supporting evidence is missing</li>
      </ul>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🧠 Complete Study Suite</h3>
      <ul>
        <li><b>Quiz Generator</b> — 5–30 Qs, Easy/Med/Hard/Mixed, MCQ/TF/Short</li>
        <li>Server-side grading, countdown timer, resume &amp; <i>Save mistakes</i></li>
        <li><b>SM-2 Flashcards</b> with spaced repetition &amp; Anki CSV export</li>
        <li>Comparison matrix with cell citations &amp; MD/CSV/PDF exports</li>
        <li>All Q&amp;A extraction, global search, notebook &amp; <code>⌘K</code> palette</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>⚡ Speed, UX &amp; Live Notifications</h3>
      <ul>
        <li>User-scoped <b>45s retrieval LRU</b> + <b>120s deterministic LLM cache</b></li>
        <li>Pooled <code>LLMAdapter</code> with <code>60s</code> circuit-breaker fallback pool</li>
        <li>SWR API caching, deduplication, retry buttons &amp; jittered backoff</li>
        <li>Responsive <b>Avatar Picker</b> &amp; top-right <b>NotificationStack</b> (Kokonut UI)</li>
        <li>Scroll restoration, reduced-motion support &amp; <code>320px → 2xl</code> layouts</li>
      </ul>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h3>🛡️ Isolated Admin &amp; Collaboration</h3>
      <ul>
        <li>Option A <b>separate Admin Worker</b> (<code>/admin</code> returns <code>404</code> publicly)</li>
        <li>RBAC: <code>user</code>, <code>moderator</code>, <code>admin</code>, <code>super_admin</code></li>
        <li>Users, quotas, moderation, ingestion jobs, RAG Playground &amp; flags</li>
        <li>Team workspaces, role invites, share links (password/expiry)</li>
        <li>Developer API keys, signed webhooks &amp; Prometheus <code>/metrics</code></li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>🤖 Autonomous Ops &amp; Monitoring</h3>
      <ul>
        <li><b>Keep-Alive Cron Worker</b> pings <code>/livez</code> every 5 min (zero cold starts)</li>
        <li><b>Health &amp; LLM Monitor Agent</b> via GitHub Actions (read-only mode)</li>
        <li>Checks API, DB, Backblaze B2, Workers &amp; LLM model availability</li>
        <li>Daily <code>09:00 AM IST</code> Gmail digest + 6-hour silent failure alerts</li>
        <li>Back-pressure guard (<code>503</code> + <code>Retry-After</code>) &amp; SSE-safe gzip</li>
      </ul>
    </td>
  </tr>
</table>

<img src="docs/assets/divider.svg" alt="" width="100%" />

## 🏗 Architecture

<div align="center">
  <img src="docs/assets/architecture.svg" alt="PDF Chatbot Production Architecture" width="100%" />
</div>

### Tech Stack

| Layer | Technology |
| --- | --- |
| **Public Frontend** | Next.js 16 (App Router), React 19, TypeScript, Tailwind CSS v4, Motion, `react-pdf`, Kokonut UI |
| **Admin Console** | Isolated Next.js 16 / `vinext` Worker (`admin-frontend/`), strict CSP, `noindex, nofollow, noarchive` |
| **Backend API** | FastAPI, SQLAlchemy 2, Alembic, PyMuPDF, Argon2, PyJWT, `httpx`, OpenAI SDK, Prometheus |
| **Database** | **Neon PostgreSQL 18.7** (`pgcrypto`, `pgvector`, GIN + cosine indexes) · SQLite for local dev |
| **Object Storage** | **Backblaze B2** (S3-compatible private bucket, short timeouts, `60s` health cache) · local disk for dev |
| **Edge & Hosting** | **Cloudflare Workers** (`vinext` + `cf` CLI, custom domains on `pdfchatbot.dpdns.org`) · **API Proxy Worker** (`api.pdfchatbot.dpdns.org`, SSE-safe) · **Render** Docker Web Service · Cron keep-alive Worker |
| **Auth & Email** | **Firebase Auth** (Email/Password verification & password-reset links + Google Sign-In over HTTPS), TOTP 2FA, optional **Brevo / Resend HTTPS APIs** & SMTP fallback |
| **CI/CD & Ops** | GitHub Actions Node 24 (`9/9` jobs: **245** pytest + SQLite/PG migrations + Docker + audits + `api-proxy-worker` tests + Worker deploys + Health Monitor) |

<img src="docs/assets/divider.svg" alt="" width="100%" />

## 📁 Project Structure

```text
.
├── backend/                   # FastAPI RAG backend & Alembic migrations
│   ├── app/
│   │   ├── api/               # Route modules (auth, admin, documents, events, quiz, flashcards, …)
│   │   ├── core/              # Config, DB, security, middleware (CSRF, SafeGZip, Backpressure), storage
│   │   └── services/          # Ingestion, retrieval cache, LLM failover, EventBus SSE, RAG, exports
│   ├── alembic/               # Schema migrations (through 0008_fk_indexes)
│   ├── tests/                 # 245-test pytest suite (SQLite + PG/pgvector smoke tests in CI)
│   └── Dockerfile             # Production container for Render / Cloudflare Containers
├── frontend/                  # Public Next.js 16 + vinext Worker (pdf-chatbot-web)
│   ├── cloudflare.config.ts   # Typed cf config with custom domain & observability
│   └── src/                   # App Router pages, RealtimeProvider, ScrollRestoration, Kokonut UI
├── admin-frontend/            # Isolated Staff Console Worker (pdf-chatbot-admin)
│   ├── cloudflare.config.ts   # Separate origin, strict CSP & noindex headers
│   └── src/                   # Login (2FA TOTP), Users, Moderation, Jobs, AI/RAG, System Health
├── api-proxy-worker/          # Fixed-origin SSE-safe API proxy Worker (api.pdfchatbot.dpdns.org)
│   ├── src/index.ts           # Streaming reverse proxy with origin & header safeguards
│   └── test/proxy.test.mjs    # Proxy security unit tests
├── keepalive-worker/          # Cloudflare Cron Worker (*/5 * * * * -> /livez)
├── deploy/
│   ├── load-balancer/         # Multi-replica Nginx & Caddy templates (for scaled deployments)
│   └── load-test/             # k6 load test script
├── scripts/
│   └── health_monitor.py      # Zero-dependency API, DB, B2, Worker & LLM health monitor
├── docs/                      # Architecture, Firebase setup, skills/MCP & animated README assets
├── .github/workflows/         # CI/CD pipeline & scheduled Health & LLM Monitor Agent
├── render.yaml                # Render Blueprint
├── firebase.json              # Firebase Auth domain & Google provider config
├── DEPLOYMENT.md              # Full production deployment guide
└── LICENSE                    # MIT License
```

<img src="docs/assets/divider.svg" alt="" width="100%" />

## 🚀 Quick Start

### Prerequisites

- **Python 3.12+**
- **Node.js 24+** and `npm`

### 1. Backend API (`:8000`)

```bash
cd backend
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python run.py
```

### 2. Public Web App (`:3000`)

```bash
cd frontend
npm install
npm run dev
```

### 3. Isolated Admin Console (`:3002`)

```bash
cd admin-frontend
npm install
npm run dev
```

> `/api/*` proxies to `http://127.0.0.1:8000` by default (override with `API_PROXY_TARGET`). See [docs/FIREBASE_AUTH_SETUP.md](docs/FIREBASE_AUTH_SETUP.md) and [DEPLOYMENT.md](DEPLOYMENT.md) for Firebase, Neon, Backblaze B2, SMTP, and Cloudflare deployment instructions.

<img src="docs/assets/divider.svg" alt="" width="100%" />

## ⚙️ Configuration

Settings load from environment variables or `.env` files at the repository root / `backend/.env`.

| Variable | Default | Purpose |
| --- | --- | --- |
| `ENVIRONMENT` | `development` | Set `production` to enforce strict secrets & cookie guardrails |
| `SECRET_KEY` / `ADMIN_SECRET_KEY` | dev default / empty | Separate 32+ char signing keys for public vs. admin JWTs |
| `DATABASE_URL` | local SQLite | PostgreSQL + `pgvector` URL (Neon recommended in production) |
| `FRONTEND_URL` / `CORS_ORIGINS` | `http://localhost:3000` | Allowed public web origin(s) (comma-separated) |
| `ADMIN_FRONTEND_URL` / `ADMIN_CORS_ORIGINS` | `http://localhost:3002` | Allowed isolated admin origin(s) (comma-separated) |
| `ADMIN_REQUIRE_MFA` | `true` | Enforce TOTP 2FA on isolated admin login (`15m` token / `8h` session) |
| `STORAGE_BACKEND` / `S3_*` | `local` | Use `s3` with Backblaze B2 or R2 for persistent PDF storage |
| `LLM_BASE_URL` / `LLM_API_KEY` / `LLM_MODEL` | empty | OpenAI-compatible provider (e.g., NVIDIA NIM); empty = local mode |
| `LLM_FALLBACK_MODELS` | empty | Comma-separated backup models for `60s` circuit-breaker failover |
| `LLM_CACHE_TTL_S` / `RETRIEVAL_CACHE_TTL_S` | `120` / `45` | Deterministic LLM (`temperature=0`) & hybrid retrieval LRU TTLs |
| `MAX_CONCURRENT_REQUESTS` | `200` | `BackpressureMiddleware` limit returning `503` + `Retry-After: 2` |
| `FIREBASE_PROJECT_ID` | empty | Enables Firebase Email/Password (verification & reset links) + Google Sign-In |
| `BREVO_API_KEY` / `RESEND_API_KEY` | empty | Optional HTTPS transactional email APIs (port `443`, works on Render Free) |
| `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASSWORD` / `SMTP_FROM` | empty | Optional SMTP fallback for local dev / self-hosted servers & monitor digests |
| `REDIS_URL` / `INGESTION_MODE` | empty / `thread` | Optional shared rate limiting, embedding cache & `redis` queue |

<img src="docs/assets/divider.svg" alt="" width="100%" />

## 🔒 Security & Reliability

- **Isolated Admin Boundary:** Dedicated `pdf-chatbot-admin` Worker, separate `ADMIN_SECRET_KEY`, `SameSite=Strict` cookies, mandatory TOTP 2FA, `X-Robots-Tag: noindex, nofollow, noarchive`, cross-origin requests blocked (`403`), and `/admin` returns `404` publicly.
- **Hardened Verification & Password Flows:** Verification-first signup (no cookies issued before verifying), Firebase Email/Password verification & link-based password reset/change (`Settings → Email me a password change link`, plus `/forgot-password`), safe verified Firebase reclamation of stale `pending_verification` signups (wipes unverified password hash & revokes prior sessions/tokens/keys), constant-time Argon2id login check, URL `?token=` stripping, atomic conditional token consumption, full session & API-key revocation on password change/reset, anti-enumeration resend/forgot responses, and HTML-escaped `http(s)://`-validated email templates.
- **Hardened Middleware & Headers:** Pure-ASGI CSRF double-submit verification, `Cache-Control: no-store` & `Pragma: no-cache` on every `/api/v1/auth/*` and `/api/v1/admin/*` response (including error responses), strict CSP (`frame-ancestors 'none'`, `object-src 'none'`, `base-uri 'self'`, `form-action 'self'`), HSTS, `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`, `Permissions-Policy`, and `SafeGZipMiddleware` (never compresses SSE streams or `Set-Cookie` responses).
- **Cleaned Attack Surface & Resilient Realtime:** Demo login/seeding and Apple Sign-In placeholder permanently removed; OpenAPI docs disabled in production (`/docs`, `/redoc`, `/openapi.json` → `404`); magic-byte/ZIP-bomb upload checks; atomic refresh-token rotation; non-blocking bounded Redis SSE publish queue with `30s` circuit breaker; `0` production `npm audit` vulnerabilities.
- **Zero-Quota-Burn Health Probes:** `/livez` bypasses DB, storage, and access logs so Render health checks and the 5-minute keep-alive Worker never burn Backblaze B2 daily request caps.
- **Read-Only Health & LLM Agent:** `health-monitor.yml` checks endpoints & LLM models with redacted logs (`LLM_AUTO_SWITCH` kept off by default) and sends daily Gmail digests.

## 🧪 Verification

```bash
# Backend full suite (245 tests)
cd backend && .venv/bin/python -m pytest -q -p no:cacheprovider --disable-warnings

# Public frontend typecheck, audit & Cloudflare build
cd frontend && npm run typecheck && npm run build:vinext

# Isolated admin console typecheck, audit & Cloudflare build
cd admin-frontend && npm run typecheck && npm run build:vinext

# API proxy Worker typecheck & security tests
cd api-proxy-worker && npm run typecheck && npm test
```

Optional multi-replica load-balancer configs ([Nginx](deploy/load-balancer/nginx.conf), [Caddy](deploy/load-balancer/Caddyfile)) and a [`k6` load test](deploy/load-test/load_test.js) are included for scaling beyond single-instance hosting.

<img src="docs/assets/divider.svg" alt="" width="100%" />

## 👥 Contributors & Credits

Contributions below are tallied from non-merge repository commit history (`76` total non-merge commits across `main`).

| Contributor | GitHub | Commits | Diff (`+` / `−`) | Key Contributions |
| --- | --- | :---: | :---: | --- |
| **Om Patel** | [@iompatel](https://github.com/iompatel) | **70** | `+92,735` / `−56,615` | Fork maintainer & lead production engineer: repository restructuring (`backend/` + `frontend/`), full platform & RBAC suite, security/quota audits, Option A isolated Admin Console (`pdf-chatbot-admin`, TOTP 2FA), Neon PG18 + Backblaze B2 + Cloudflare custom domains (`pdfchatbot.dpdns.org`), SSE-safe `api-proxy-worker`, `/livez` split & keep-alive Worker, Health/LLM Monitor Agent, Node 24 CI/CD (`9/9` jobs), Firebase Email/Password verification & link-based password change/reset, Brevo/Resend HTTPS email support, non-blocking Redis SSE fan-out, real-time caching & failover, `BackpressureMiddleware`, Kokonut UI (`AvatarPicker` + `NotificationStack`), responsive polish, site credits & MIT license |
| **Jay Chavda** | [@ijaychavda](https://github.com/ijaychavda) | **6** | `+56,143` / `−288` | Original creator of [`ijaychavda/pdf-chatbot`](https://github.com/ijaychavda/pdf-chatbot): initial offline-first PDF RAG chatbot & quiz generator, Apple HIG-inspired UI v2, initial Firebase Auth integration, Cloudflare Workers (`vinext`) scaffold & initial GitHub Actions CI/CD workflow |

<sub>Om Patel's commit count combines git author identities <code>Aum patel</code> (59), <code>ompatelaus</code> (9), <code>Om Patel</code> (1), and <code>iompatel</code> (1). Jay Chavda is credited under <code>Chavda Jay</code> (6).</sub>

### Built With Open Source & Free-Tier Platforms

- **Core:** [FastAPI](https://fastapi.tiangolo.com/), [Next.js](https://nextjs.org/), [React](https://react.dev/), [SQLAlchemy](https://www.sqlalchemy.org/), [Alembic](https://alembic.sqlalchemy.org/), [PyMuPDF](https://pymupdf.readthedocs.io/), [Tailwind CSS](https://tailwindcss.com/)
- **UI & Components:** [Kokonut UI](https://kokonutui.com/) (`AvatarPicker`, `NotificationStack`), [Lucide](https://lucide.dev/), [Motion](https://motion.dev/), [`react-pdf`](https://react-pdf.org/)
- **Infrastructure & AI:** [Cloudflare Workers](https://workers.cloudflare.com/) & [`vinext`](https://github.com/cloudflare/vinext), [Render](https://render.com/), [Neon](https://neon.tech/) (`pgvector`), [Backblaze B2](https://www.backblaze.com/cloud-storage), [Firebase Auth](https://firebase.google.com/products/auth), [NVIDIA NIM](https://build.nvidia.com/)

<img src="docs/assets/divider.svg" alt="" width="100%" />

## 📄 License

Distributed under the **MIT License** — see [LICENSE](LICENSE) for details.

> **Upstream Note:** This repository is a fork of [`ijaychavda/pdf-chatbot`](https://github.com/ijaychavda/pdf-chatbot), which did not include a license file at fork time. Credits are preserved for all contributors in both [LICENSE](LICENSE) and the Contributors table above.

<div align="center">
  <br />
  <sub>Maintained with care by <a href="https://github.com/iompatel">@iompatel</a> · Powered by RAG, SSE &amp; Cloudflare Workers</sub>
</div>
