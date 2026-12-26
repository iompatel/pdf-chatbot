from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import delete, select

from app.core.config import get_settings
from app.core.db import session_scope
from app.core.storage import get_storage
from app.models import Document, DocumentChunk, IngestionJob, User, utcnow
from app.services.document_insights import build_insights
from app.services.embeddings import EmbeddingProviderError, get_embedder, stored_vector_dimension
from app.services.limits import increment_usage, resolve_user_limits
from app.services.parsers import parse_file
from app.services.pdf_parser import (
    PdfError,
    PdfInvalidPassword,
    PdfOcrRequired,
    PdfParseError,
    PdfPasswordRequired,
    chunk_document,
)

logger = logging.getLogger(__name__)

PROCESSING_STATUSES = ("queued", "parsing", "ocr", "indexing")


class JobCanceled(Exception):
    pass


def _notify_document_event(user_id: str, event: str, payload: dict) -> None:
    from app.services.webhooks import dispatch_event_async

    dispatch_event_async(user_id, event, payload)


def _is_stale_job(db, job: IngestionJob) -> bool:
    """True when a newer queued/running/succeeded job exists for the same document."""
    newer = db.scalar(
        select(IngestionJob.id)
        .where(
            IngestionJob.document_id == job.document_id,
            IngestionJob.id != job.id,
            IngestionJob.created_at >= job.created_at,
            IngestionJob.status.in_(("queued", "running", "succeeded")),
        )
        .limit(1)
    )
    return newer is not None


def _embedding_text(title: str, section: str | None, page: int, content: str) -> str:
    return f"[Document: {title} | Section: {section or 'General'} | Page: {page}]\n{content}"


REDIS_QUEUE_KEY = "pdfchat:ingestion:queue"


class IngestionManager:
    def __init__(self) -> None:
        self._executor: ThreadPoolExecutor | None = None
        self._lock = threading.Lock()
        self._redis_thread: threading.Thread | None = None
        self._redis_stop = threading.Event()
        self._redis_warned = False

    def _redis_client(self):
        settings = get_settings()
        if not settings.redis_url:
            return None
        try:
            import redis  # type: ignore[import-not-found]

            return redis.Redis.from_url(settings.redis_url, socket_connect_timeout=1.0, socket_timeout=5.0, decode_responses=True)
        except Exception as exc:  # pragma: no cover - optional dependency
            if not self._redis_warned:
                logger.warning("Redis ingestion queue unavailable; falling back to thread pool: %s", exc)
                self._redis_warned = True
            return None

    def _ensure_redis_worker(self, client) -> None:
        with self._lock:
            if self._redis_thread is not None and self._redis_thread.is_alive():
                return
            self._redis_stop.clear()

            def worker() -> None:
                while not self._redis_stop.is_set():
                    try:
                        item = client.blpop([REDIS_QUEUE_KEY], timeout=2)
                    except Exception:
                        time.sleep(1)
                        continue
                    if not item:
                        continue
                    job_id = str(item[1])
                    try:
                        self._run_job(job_id, None)
                    except Exception:
                        logger.exception("Redis ingestion worker failed for job %s", job_id)

            self._redis_thread = threading.Thread(target=worker, name="pdf-ingest-redis", daemon=True)
            self._redis_thread.start()

    def _get_executor(self) -> ThreadPoolExecutor:
        with self._lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=max(1, get_settings().ingestion_workers),
                    thread_name_prefix="pdf-ingest",
                )
            return self._executor

    def enqueue(
        self,
        document_id: str,
        *,
        password: str | None = None,
        sync: bool = False,
        wait: bool = False,
    ) -> str | None:
        """Create a persisted job and schedule it. Password is kept in memory only.

        ``sync`` runs the job inline. ``wait`` still uses the worker pool but blocks the
        caller until the job finishes — used by unlock so a wrong password can be
        reported in the same request regardless of the active ingestion mode.
        """
        settings = get_settings()
        with session_scope() as db:
            doc = db.get(Document, document_id)
            if doc is None:
                return None
            job = IngestionJob(
                document_id=doc.id,
                user_id=doc.user_id,
                stage="queued",
                status="queued",
                progress_pct=0,
            )
            db.add(job)
            doc.status = "queued"
            doc.progress_pct = 0
            doc.stage_message = "Queued for indexing"
            doc.error_message = None
            if password:
                doc.requires_password = False
            db.flush()
            job_id = job.id
            db.commit()

        if sync or settings.ingestion_mode.lower() == "inline":
            self._run_job(job_id, password)
        elif settings.ingestion_mode.lower() == "redis" and password is None:
            client = self._redis_client()
            queued = False
            if client is not None:
                try:
                    client.rpush(REDIS_QUEUE_KEY, job_id)
                    self._ensure_redis_worker(client)
                    queued = True
                except Exception as exc:  # pragma: no cover - optional Redis
                    logger.warning("Could not enqueue ingestion job in Redis; using thread pool: %s", exc)
            if not queued:
                future = self._get_executor().submit(self._run_job, job_id, password)
                if wait:
                    future.result()
        else:
            future = self._get_executor().submit(self._run_job, job_id, password)
            if wait:
                future.result()
        return job_id

    def recover_pending(self) -> int:
        """Re-enqueue documents that were mid-flight when the process stopped."""
        settings = get_settings()
        if settings.redis_url:
            client = self._redis_client()
            if client is not None:
                try:
                    # Only one replica performs startup recovery.
                    if not client.set("pdfchat:ingestion:recovery-lock", "1", nx=True, ex=120):
                        return 0
                except Exception:
                    pass
        count = 0
        with session_scope() as db:
            docs = db.scalars(
                select(Document).where(Document.status.in_(PROCESSING_STATUSES))
            ).all()
            ids = [d.id for d in docs]
        for document_id in ids:
            self.enqueue(document_id)
            count += 1
        return count

    def shutdown(self) -> None:
        self._redis_stop.set()
        with self._lock:
            if self._executor is not None:
                self._executor.shutdown(wait=False, cancel_futures=True)
                self._executor = None
            self._redis_thread = None

    def _run_job(self, job_id: str, password: str | None) -> None:
        with session_scope() as db:
            job = db.get(IngestionJob, job_id)
            doc = db.get(Document, job.document_id) if job else None
            if not job or not doc or doc.status == "deleted":
                return
            db.refresh(job)
            if job.status == "canceled":
                return
            if _is_stale_job(db, job):
                job.status = "canceled"
                job.stage = "canceled"
                job.finished_at = utcnow()
                job.error_log = "Superseded by a newer indexing job"
                db.commit()
                return
            job.status = "running"
            job.stage = "parsing"
            job.attempts += 1
            job.started_at = utcnow()
            doc.status = "parsing"
            doc.progress_pct = 5
            doc.stage_message = "Reading document structure"
            doc.error_message = None
            db.commit()

            document_id = doc.id
            user_id = doc.user_id
            title = doc.title
            storage_key = doc.storage_key
            try:
                embedder = get_embedder()
                if get_settings().is_postgres:
                    stored_dim = stored_vector_dimension(db)
                    if stored_dim is not None and stored_dim != int(embedder.dim):
                        raise EmbeddingProviderError(
                            f"The database stores vector({stored_dim}) embeddings but the active embedder produces "
                            f"{embedder.dim}-dimension vectors. Run scripts/reembed_with_new_dimension.py "
                            f"--dimension {embedder.dim} and reindex your documents."
                        )
                data = get_storage().read(storage_key)
                last_progress = {"at": 0.0}

                def progress(stage: str, pct: int) -> None:
                    now = time.monotonic()
                    if now - last_progress["at"] < 0.4:
                        return
                    last_progress["at"] = now
                    labels = {
                        "parsing": "Extracting text, headings & tables",
                        "ocr": "Running OCR on scanned pages",
                        "indexing": "Generating embeddings",
                    }
                    db.refresh(job)
                    if job.status == "canceled":
                        raise JobCanceled()
                    job.stage = stage
                    job.progress_pct = pct
                    doc.status = stage
                    doc.progress_pct = pct
                    doc.stage_message = labels.get(stage, stage.title())
                    db.commit()

                owner = db.get(User, user_id)
                user_limits = resolve_user_limits(db, owner) if owner is not None else {}
                max_pages = user_limits.get("max_pages")
                parsed = parse_file(
                    data,
                    filename=doc.original_name,
                    password=password,
                    progress_callback=progress,
                    max_pages=max_pages,
                )
                if max_pages is not None and parsed.page_count > int(max_pages):
                    raise PdfParseError(f"This document exceeds the {max_pages}-page limit for your plan.")
                if password:
                    doc.requires_password = False
                    doc.error_message = None

                job.stage = "indexing"
                job.progress_pct = 58
                doc.status = "indexing"
                doc.progress_pct = 58
                doc.stage_message = "Chunking document"
                doc.page_count = parsed.page_count
                doc.is_scanned = parsed.is_scanned
                doc.ocr_pages = parsed.ocr_pages
                db.commit()

                chunks = chunk_document(parsed)
                if not chunks:
                    raise PdfParseError("No readable text could be extracted from this document.")
                insights = build_insights(chunks, title=title)
                doc.summary_text = insights["summary_text"]
                doc.insights_json = insights["insights_json"]
                doc.starter_questions = insights["starter_questions"]

                texts = [
                    _embedding_text(title, chunk.section_title, chunk.page_number, chunk.content)
                    for chunk in chunks
                ]
                vectors: list[list[float]] = []
                batch_size = 32
                for start in range(0, len(texts), batch_size):
                    vectors.extend(embedder.embed_documents(texts[start : start + batch_size]))
                    done = min(len(texts), start + batch_size)
                    pct = 60 + int(done / max(1, len(texts)) * 32)
                    db.refresh(job)
                    if job.status == "canceled":
                        raise JobCanceled()
                    job.progress_pct = pct
                    doc.progress_pct = pct
                    doc.stage_message = f"Embedding passages {done}/{len(texts)}"
                    db.commit()

                # Replace chunks only after parsing + embedding succeeded.
                db.refresh(job)
                if job.status == "canceled":
                    raise JobCanceled()
                if _is_stale_job(db, job):
                    job.status = "canceled"
                    job.stage = "canceled"
                    job.finished_at = utcnow()
                    job.error_log = "Superseded by a newer indexing job"
                    db.commit()
                    return
                db.execute(delete(DocumentChunk).where(DocumentChunk.document_id == document_id))
                db.flush()
                for chunk, vector in zip(chunks, vectors):
                    db.add(
                        DocumentChunk(
                            document_id=document_id,
                            user_id=user_id,
                            chunk_index=chunk.chunk_index,
                            page_number=chunk.page_number,
                            section_title=chunk.section_title,
                            content=chunk.content,
                            token_count=chunk.token_count,
                            bbox_json=chunk.bbox_json,
                            embedding=vector,
                            embedding_model=embedder.model_id,
                        )
                    )
                now = utcnow()
                doc.chunk_count = len(chunks)
                doc.embedding_model = embedder.model_id
                doc.status = "ready"
                doc.progress_pct = 100
                doc.stage_message = "Ready to chat"
                doc.error_message = None
                doc.requires_password = False
                doc.updated_at = now
                job.stage = "ready"
                job.status = "succeeded"
                job.progress_pct = 100
                job.finished_at = now
                job.error_log = None
                increment_usage(db, user_id, ocr_pages=int(parsed.ocr_pages or 0))
                db.commit()
                _notify_document_event(
                    user_id,
                    "document.ingested",
                    {"document_id": document_id, "title": title, "status": "ready", "chunk_count": len(chunks)},
                )
            except JobCanceled:
                now = utcnow()
                if not _is_stale_job(db, job):
                    doc.status = "failed"
                    doc.stage_message = "Canceled"
                    doc.error_message = "Indexing was canceled by an administrator."
                    doc.updated_at = now
                job.status = "canceled"
                job.stage = "canceled"
                job.finished_at = now
                job.error_log = "Canceled by administrator"
                db.commit()
            except PdfPasswordRequired as exc:
                self._fail(db, doc, job, str(exc), requires_password=True)
            except PdfInvalidPassword as exc:
                self._fail(db, doc, job, str(exc), requires_password=True)
            except PdfOcrRequired as exc:
                self._fail(db, doc, job, str(exc), requires_password=bool(doc.requires_password))
            except PdfError as exc:
                self._fail(db, doc, job, str(exc), requires_password=bool(doc.requires_password))
            except EmbeddingProviderError as exc:
                self._fail(db, doc, job, str(exc), requires_password=bool(doc.requires_password))
            except Exception:
                logger.exception("Unexpected ingestion failure for document %s", document_id)
                self._fail(
                    db,
                    doc,
                    job,
                    "Indexing failed unexpectedly. Please retry. If the problem persists, try re-uploading the PDF.",
                    requires_password=bool(doc.requires_password),
                )

    @staticmethod
    def _fail(db, doc: Document, job: IngestionJob, message: str, *, requires_password: bool) -> None:
        now = utcnow()
        stale = _is_stale_job(db, job)
        if not stale:
            doc.status = "failed"
            doc.stage_message = "Password required" if requires_password else "Indexing failed"
            doc.error_message = message
            doc.requires_password = requires_password
            doc.updated_at = now
        job.status = "failed"
        job.stage = "failed"
        job.finished_at = now
        job.error_log = message
        if job.progress_pct is not None and job.progress_pct < 10:
            job.progress_pct = 0
        db.commit()
        if stale:
            return
        try:
            from app.services.email import send_ingestion_failure_email

            owner = db.get(User, doc.user_id)
            send_ingestion_failure_email(
                user_email=owner.email if owner is not None else None,
                document_title=doc.title,
                error=message,
            )
        except Exception:
            logger.debug("Failure email skipped", exc_info=True)
        _notify_document_event(
            doc.user_id,
            "document.failed",
            {"document_id": doc.id, "title": doc.title, "status": "failed", "error": message},
        )


ingestion_manager = IngestionManager()
