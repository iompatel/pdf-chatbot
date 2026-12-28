from __future__ import annotations

import hmac
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import text

from app.api import (
    admin_ai,
    admin_auth,
    admin_content,
    admin_jobs,
    admin_plans,
    admin_platform,
    admin_system,
    admin_users,
    auth,
    collections,
    compare,
    conversations,
    dashboard,
    developer,
    documents,
    events,
    flashcards,
    me,
    mfa,
    public_config,
    qa,
    saved,
    quiz,
    search,
    shares,
    workspaces,
)
from app.core.config import get_settings
from app.core.db import engine, init_db
from app.core.middleware import (
    BackpressureMiddleware,
    RuntimeConfigMiddleware,
    SafeGZipMiddleware,
    SecurityMiddleware,
)
from app.core.observability import JsonFormatter, ObservabilityMiddleware, render_prometheus
from app.core.storage import get_storage
from app.services.events import start_event_bridge, stop_event_bridge
from app.services.ingestion import ingestion_manager
from app.services.pdf_parser import ocr_available

logger = logging.getLogger("app")


def configure_logging(level: str, *, json_logs: bool | None = None) -> None:
    if json_logs is None:
        json_logs = get_settings().log_json
    handler = logging.StreamHandler()
    if json_logs:
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=getattr(logging, level.upper(), logging.INFO), handlers=[handler], force=True)
    # Keep noisy third-party loggers quiet so document text never ends up in logs.
    for noisy in ("httpx", "httpcore", "openai", "botocore", "pdfminer", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    try:
        import anyio

        limiter = anyio.to_thread.current_default_thread_limiter()
        if limiter.total_tokens < 120:
            limiter.total_tokens = 120
    except Exception:
        pass
    configure_logging(settings.log_level, json_logs=settings.log_json)
    init_db()
    try:
        from app.core.db import SessionLocal
        from app.services.runtime_config import apply_runtime_overrides

        with SessionLocal() as _cfg_db:
            apply_runtime_overrides(_cfg_db)
    except Exception:
        logger.exception("Could not apply runtime configuration overrides")
    import threading

    def _background_startup_checks() -> None:
        try:
            ok, info = get_storage().health()
            if not ok:
                logger.warning("Storage backend is not ready: %s", info)
        except Exception:
            logger.exception("Storage backend health check failed")
        try:
            recovered = ingestion_manager.recover_pending()
            if recovered:
                logger.info("Re-queued %d interrupted ingestion job(s)", recovered)
        except Exception:
            logger.exception("Could not recover pending ingestion jobs")

    # Skip blocking startup port-bind on external B2 storage health checks during cold starts.
    if settings.environment.lower() != "test":
        threading.Thread(
            target=_background_startup_checks,
            name="startup-checks",
            daemon=True,
        ).start()
    else:
        _background_startup_checks()
    start_event_bridge()
    logger.info(
        "API ready · ai_mode=%s · embedding_mode=%s · db=%s",
        settings.ai_mode,
        settings.embedding_mode,
        "postgresql" if settings.is_postgres else "sqlite",
    )
    yield
    stop_event_bridge()
    ingestion_manager.shutdown()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.version,
        description="Multi-PDF RAG chatbot API: auth, ingestion, hybrid retrieval, grounded SSE chat.",
        lifespan=lifespan,
        docs_url=None if settings.is_production else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_production else "/openapi.json",
    )

    cors_origins = settings.cors_origin_list
    if "*" in cors_origins:
        raise RuntimeError(
            "CORS_ORIGINS must not contain '*' when credentialed CORS (allow_credentials=True) is enabled."
        )

    app.add_middleware(RuntimeConfigMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-CSRF-Token",
            "X-Request-ID",
            "X-API-Key",
            "X-Share-Password",
            "Accept",
        ],
        expose_headers=[
            "Content-Disposition",
            "X-Request-ID",
            "X-MFA-Required",
            "X-Share-Password-Required",
        ],
    )
    app.add_middleware(SecurityMiddleware)
    app.add_middleware(SafeGZipMiddleware, minimum_size=1024, compresslevel=5)
    app.add_middleware(
        BackpressureMiddleware,
        max_concurrent=settings.max_concurrent_requests,
        api_prefix=settings.api_prefix,
    )
    app.add_middleware(ObservabilityMiddleware)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = exc.errors()
        parts: list[str] = []
        detailed: list[dict[str, str]] = []
        for err in errors:
            loc = [str(p) for p in err.get("loc", []) if p not in {"body", "query", "path", "form"}]
            msg = str(err.get("msg", "Invalid value.")).replace("Value error, ", "")
            field = ".".join(loc)
            parts.append(f"{field}: {msg}" if field else msg)
            detailed.append({"field": ".".join(str(p) for p in err.get("loc", [])), "message": msg})
        return JSONResponse(
            status_code=422,
            content={"detail": parts[0] if parts else "Please check the submitted values.", "errors": detailed},
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(
            status_code=500,
            content={"detail": "Something went wrong on our side. Please try again."},
        )

    def _health_payload() -> tuple[dict, bool]:
        current = get_settings()
        db_kind = "postgresql" if current.is_postgres else "sqlite"
        db_ok = True
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception:
            db_ok = False
        try:
            storage_ok, _info = get_storage().health()
        except Exception:
            storage_ok = False
        is_ok = db_ok and storage_ok
        if current.is_production:
            return (
                {
                    "status": "ok" if is_ok else "degraded",
                    "version": current.version,
                    "database": "ok" if db_ok else "unavailable",
                    "storage": "ok" if storage_ok else "unavailable",
                },
                is_ok,
            )
        embedding_model = (
            current.embedding_model
            if current.provider_embedding_enabled
            else f"local-hash-v1 ({current.embedding_dim}d)"
        )
        return (
            {
                "status": "ok" if is_ok else "degraded",
                "version": current.version,
                "environment": current.environment,
                "database": db_kind if db_ok else "unavailable",
                "storage": "ok" if storage_ok else "unavailable",
                "ai_mode": current.ai_mode,
                "llm_model": current.llm_model if current.llm_enabled else None,
                "embedding_mode": current.embedding_mode,
                "embedding_model": embedding_model,
                "ocr_enabled": ocr_available(),
                "max_upload_mb": current.max_file_mb,
                "max_files_per_batch": current.max_files_per_batch,
            },
            is_ok,
        )

    @app.get("/metrics", tags=["ops"])
    @app.get(f"{settings.api_prefix}/metrics", tags=["ops"])
    def metrics(request: Request) -> PlainTextResponse:
        current = get_settings()
        if not current.metrics_enabled:
            raise HTTPException(status_code=404, detail="Metrics are disabled.")
        token = current.metrics_token or ""
        if not token and current.is_production:
            raise HTTPException(status_code=404, detail="Metrics are disabled.")
        if token:
            auth = request.headers.get("authorization", "")
            supplied = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
            if not supplied or not hmac.compare_digest(
                supplied.encode("utf-8"),
                token.encode("utf-8"),
            ):
                raise HTTPException(status_code=403, detail="Invalid metrics token.")
        return PlainTextResponse(
            render_prometheus(),
            media_type="text/plain; version=0.0.4",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/livez", tags=["ops"])
    def livez() -> JSONResponse:
        # Process liveness only (no DB or external storage calls) so transient
        # object-storage outages or daily quota caps never mark the API unroutable.
        return JSONResponse(
            status_code=200,
            content={"status": "ok"},
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/health", tags=["ops"])
    @app.get(f"{settings.api_prefix}/health", tags=["ops"])
    def health() -> JSONResponse:
        payload, is_ok = _health_payload()
        return JSONResponse(
            status_code=200 if is_ok else 503,
            content=payload,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/", tags=["ops"])
    def root() -> dict:
        return {
            "name": settings.app_name,
            "version": settings.version,
            "api": settings.api_prefix,
            "health": "/health",
            "docs": None if settings.is_production else "/docs",
        }

    prefix = settings.api_prefix
    app.include_router(auth.router, prefix=prefix)
    app.include_router(me.router, prefix=prefix)
    app.include_router(collections.router, prefix=prefix)
    app.include_router(documents.router, prefix=prefix)
    app.include_router(events.router, prefix=prefix)
    app.include_router(dashboard.router, prefix=prefix)
    app.include_router(conversations.router, prefix=prefix)
    app.include_router(saved.router, prefix=prefix)
    app.include_router(qa.router, prefix=prefix)
    app.include_router(quiz.router, prefix=prefix)
    app.include_router(admin_auth.router, prefix=prefix)
    app.include_router(admin_users.router, prefix=prefix)
    app.include_router(admin_system.router, prefix=prefix)
    app.include_router(admin_content.router, prefix=prefix)
    app.include_router(admin_jobs.router, prefix=prefix)
    app.include_router(admin_ai.router, prefix=prefix)
    app.include_router(admin_plans.router, prefix=prefix)
    app.include_router(admin_platform.router, prefix=prefix)
    app.include_router(public_config.router, prefix=prefix)
    app.include_router(compare.router, prefix=prefix)
    app.include_router(search.router, prefix=prefix)
    app.include_router(flashcards.router, prefix=prefix)
    app.include_router(shares.router, prefix=prefix)
    app.include_router(workspaces.router, prefix=prefix)
    app.include_router(developer.router, prefix=prefix)
    app.include_router(mfa.router, prefix=prefix)
    return app


app = create_app()
