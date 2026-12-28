# Horizontal Scaling & Load Balancer Guide

The API keeps auth, database, and storage state in shared services (JWT + HttpOnly cookie auth, Neon Postgres, S3/Backblaze B2 storage, bounded `BackpressureMiddleware`, `/livez` liveness vs `/health` readiness). Retrieval cache is per-instance and re-checks document access on every cache hit.

**Realtime SSE:** Set `REDIS_URL` so live events fan out across replicas through Redis pub/sub (`pdfchat:events`). Without `REDIS_URL`, each process delivers SSE only to clients connected to that same process; for multiple API workers either configure Redis or run a single API instance for `/api/v1/events/stream`.

## Ready-to-Use Configs
- **`nginx.conf`** — `least_conn` upstream pool, keep-alive connections, auth rate limiting, `/livez` checks, unbuffered SSE routing.
- **`Caddyfile`** — automatic HTTPS, `least_conn`, active `/livez` health probes, `flush_interval -1` for SSE.
- **`../load-test/load_test.js`** — `k6` benchmark covering `/livez`, `/health`, `/api/v1/auth/providers`, and optional authenticated reads.

## Scaling Steps (When Traffic Outgrows Free Single-Instance)
1. **Multi-instance API:** Deploy 2+ API replicas behind Cloudflare Load Balancing, Nginx, or Caddy pointing health checks at **`/livez`** (never `/health`).
2. **Shared Redis (`REDIS_URL`):** Required for cross-replica SSE fan-out; also enables distributed ingestion (`INGESTION_MODE=redis`) and shared rate limiting across replicas.
3. **Database Pooling:** Switch read/app workers to Neon's pooled endpoint (`DATABASE_URL` with PgBouncer) while running Alembic migrations against `DATABASE_URL_UNPOOLED`.
4. **LLM Failover Pool:** Set `LLM_FALLBACK_MODELS=model-a,model-b` in Render so `LLMAdapter` automatically fails over and circuit-breaks slow/429/5xx models for 60s.
5. **Run Load Tests:**
   ```bash
   BASE_URL=https://pdf-chatbot-api-2qym.onrender.com k6 run deploy/load-test/load_test.js
   ```
