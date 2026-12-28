# Horizontal Scaling & Load Balancer Guide

This backend is already **stateless** (JWT + HttpOnly cookie auth, Neon Postgres, S3/Backblaze B2 storage, bounded `BackpressureMiddleware`, `/livez` liveness vs `/health` readiness).

## Ready-to-Use Configs
- **`nginx.conf`** — `least_conn` upstream pool, keep-alive connections, auth rate limiting, `/livez` checks, unbuffered SSE routing.
- **`Caddyfile`** — automatic HTTPS, `least_conn`, active `/livez` health probes, `flush_interval -1` for SSE.
- **`../load-test/load_test.js`** — `k6` benchmark covering `/livez`, `/health`, `/api/v1/auth/providers`, and optional authenticated reads.

## Scaling Steps (When Traffic Outgrows Free Single-Instance)
1. **Multi-instance API:** Deploy 2+ API replicas behind Cloudflare Load Balancing, Nginx, or Caddy pointing health checks at **`/livez`** (never `/health`).
2. **Shared Redis (`REDIS_URL`):** Enables distributed ingestion (`INGESTION_MODE=redis`) and shared rate limiting across replicas.
3. **Database Pooling:** Switch read/app workers to Neon's pooled endpoint (`DATABASE_URL` with PgBouncer) while running Alembic migrations against `DATABASE_URL_UNPOOLED`.
4. **LLM Failover Pool:** Set `LLM_FALLBACK_MODELS=model-a,model-b` in Render so `LLMAdapter` automatically fails over and circuit-breaks slow/429/5xx models for 60s.
5. **Run Load Tests:**
   ```bash
   BASE_URL=https://pdf-chatbot-api-2qym.onrender.com k6 run deploy/load-test/load_test.js
   ```
