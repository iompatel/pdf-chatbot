from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import delete as sa_delete, func, or_, select, update
from sqlalchemy.orm import Session

from app.api.deps import (
    confirm_admin_credentials,
    enforce_rate_limit,
    ensure_can_manage_user,
    manageable_owner_clause,
    require_admin,
    require_moderator,
    require_super_admin,
)
from app.core.db import get_db
from app.core.storage import LocalStorage, get_storage
from app.models import Document, IngestionJob, User, utcnow
from app.serializers import iso
from app.services.audit import record_audit
from app.services.ingestion import PROCESSING_STATUSES, ingestion_manager
from app.core.sql_utils import like_pattern

router = APIRouter(prefix="/admin", tags=["admin-jobs"])


class StorageCleanupRequest(BaseModel):
    keys: list[str] = Field(min_length=1, max_length=1000)
    password: str = Field(min_length=1, max_length=128)


def _job_out(job: IngestionJob, doc: Document | None, owner: User | None) -> dict[str, Any]:
    duration_ms = None
    if job.started_at and job.finished_at:
        duration_ms = max(0, int((job.finished_at - job.started_at).total_seconds() * 1000))
    return {
        "id": job.id,
        "document_id": job.document_id,
        "document_title": doc.title if doc else None,
        "document_original_name": doc.original_name if doc else None,
        "document_status": doc.status if doc else None,
        "page_count": doc.page_count if doc else None,
        "owner": {"id": owner.id, "email": owner.email, "full_name": owner.full_name} if owner else None,
        "owner_id": job.user_id,
        "stage": job.stage,
        "status": job.status,
        "attempts": job.attempts,
        "progress_pct": job.progress_pct,
        "error_log": job.error_log,
        "started_at": iso(job.started_at),
        "finished_at": iso(job.finished_at),
        "created_at": iso(job.created_at),
        "duration_ms": duration_ms,
    }


@router.get("/jobs")
def admin_list_jobs(
    status_filter: str | None = Query(default=None, alias="status"),
    stage: str | None = Query(default=None),
    owner_id: str | None = Query(default=None),
    document_id: str | None = Query(default=None),
    search: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    filters = []
    visibility = manageable_owner_clause(actor, IngestionJob.user_id)
    if visibility is not None:
        filters.append(visibility)
    if status_filter and status_filter not in {"all", ""}:
        if status_filter == "active":
            filters.append(IngestionJob.status.in_(("queued", "running")))
        else:
            filters.append(IngestionJob.status == status_filter)
    if stage:
        filters.append(IngestionJob.stage == stage)
    if owner_id:
        filters.append(IngestionJob.user_id == owner_id)
    if document_id:
        filters.append(IngestionJob.document_id == document_id)
    has_search = bool(search and search.strip())
    if has_search:
        needle = like_pattern(search.strip())
        filters.append(
            or_(
                Document.title.ilike(needle, escape="\\"),
                Document.original_name.ilike(needle, escape="\\"),
                User.email.ilike(needle, escape="\\"),
            )
        )
    count_stmt = select(func.count(IngestionJob.id))
    if has_search:
        count_stmt = (
            count_stmt.outerjoin(Document, Document.id == IngestionJob.document_id)
            .outerjoin(User, User.id == IngestionJob.user_id)
        )
    total = int(db.scalar(count_stmt.where(*filters)) or 0)
    rows = db.execute(
        select(
            IngestionJob,
            Document.title,
            Document.original_name,
            Document.status,
            Document.page_count,
            User.id,
            User.email,
            User.full_name,
        )
        .outerjoin(Document, Document.id == IngestionJob.document_id)
        .outerjoin(User, User.id == IngestionJob.user_id)
        .where(*filters)
        .order_by(IngestionJob.created_at.desc(), IngestionJob.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    items = []
    for job, doc_title, doc_orig, doc_status, doc_pages, uid, uemail, ufull_name in rows:
        duration_ms = None
        if job.started_at and job.finished_at:
            duration_ms = max(0, int((job.finished_at - job.started_at).total_seconds() * 1000))
        items.append(
            {
                "id": job.id,
                "document_id": job.document_id,
                "document_title": doc_title,
                "document_original_name": doc_orig,
                "document_status": doc_status,
                "page_count": doc_pages,
                "owner": {"id": uid, "email": uemail, "full_name": ufull_name} if uid else None,
                "owner_id": job.user_id,
                "stage": job.stage,
                "status": job.status,
                "attempts": job.attempts,
                "progress_pct": job.progress_pct,
                "error_log": job.error_log,
                "started_at": iso(job.started_at),
                "finished_at": iso(job.finished_at),
                "created_at": iso(job.created_at),
                "duration_ms": duration_ms,
            }
        )
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.post("/jobs/retry-failed")
def admin_retry_failed_jobs(
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    enforce_rate_limit(request, "admin:jobs:retry", 10, 3600, suffix=actor.id)
    stmt = select(Document.id, Document.storage_key).where(
        Document.status == "failed", Document.requires_password.is_(False)
    )
    visibility = manageable_owner_clause(actor, Document.user_id)
    if visibility is not None:
        stmt = stmt.where(visibility)
    docs = db.execute(stmt).all()
    storage = get_storage()
    to_enqueue: list[str] = []
    skipped = 0
    for doc_id, storage_key in docs:
        try:
            if not storage.exists(storage_key):
                skipped += 1
                continue
        except Exception:
            skipped += 1
            continue
        to_enqueue.append(doc_id)
    record_audit(
        db,
        actor=actor,
        action="job.retry_failed",
        target_type="job",
        target_id="bulk",
        after={"queued": len(to_enqueue), "skipped": skipped},
        request=request,
    )
    db.commit()
    queued: list[str] = []
    for doc_id in to_enqueue:
        if ingestion_manager.enqueue(doc_id):
            queued.append(doc_id)
        else:
            skipped += 1
    return {"ok": True, "queued": len(queued), "skipped": skipped, "document_ids": queued}


@router.delete("/jobs/cleanup")
def admin_cleanup_jobs(
    request: Request,
    older_than_days: int = Query(default=30, ge=1, le=3650),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    cutoff = utcnow() - timedelta(days=older_than_days)
    del_stmt = sa_delete(IngestionJob).where(
        IngestionJob.status == "succeeded",
        func.coalesce(IngestionJob.finished_at, IngestionJob.created_at) < cutoff,
    )
    visibility = manageable_owner_clause(actor, IngestionJob.user_id)
    if visibility is not None:
        del_stmt = del_stmt.where(visibility)
    result = db.execute(del_stmt)
    count = int(result.rowcount or 0)
    record_audit(
        db,
        actor=actor,
        action="job.cleanup",
        target_type="job",
        target_id="bulk",
        after={"deleted": count, "older_than_days": older_than_days},
        request=request,
    )
    db.commit()
    return {"ok": True, "deleted": count}


@router.post("/jobs/{job_id}/retry")
def admin_retry_job(
    job_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    job = db.get(IngestionJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    doc = db.get(Document, job.document_id, with_for_update=True)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    owner = db.get(User, doc.user_id)
    if owner is not None:
        ensure_can_manage_user(actor, owner)
    if doc.status in PROCESSING_STATUSES:
        raise HTTPException(status_code=409, detail="This document is already being processed.")
    if doc.requires_password:
        raise HTTPException(status_code=409, detail="Password-protected documents must be unlocked first.")
    try:
        file_exists = get_storage().exists(doc.storage_key)
    except Exception:
        file_exists = False
    if not file_exists:
        raise HTTPException(status_code=404, detail="Stored file not found.")
    record_audit(
        db,
        actor=actor,
        action="job.retry",
        target_type="job",
        target_id=job.id,
        after={"document_id": doc.id},
        request=request,
    )
    db.commit()
    new_job_id = ingestion_manager.enqueue(doc.id)
    return {"ok": True, "job_id": new_job_id, "document_id": doc.id}


@router.post("/jobs/{job_id}/cancel")
def admin_cancel_job(
    job_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    job = db.get(IngestionJob, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found.")
    owner = db.get(User, job.user_id)
    if owner is not None:
        ensure_can_manage_user(actor, owner)
    if job.status in {"succeeded", "failed", "canceled"}:
        raise HTTPException(status_code=409, detail=f"Job is already {job.status}.")
    now = utcnow()
    canceled = db.execute(
        update(IngestionJob)
        .where(
            IngestionJob.id == job.id,
            IngestionJob.status.notin_(("succeeded", "failed", "canceled")),
        )
        .values(
            status="canceled",
            stage="canceled",
            finished_at=now,
            error_log="Canceled by administrator",
        )
    )
    if canceled.rowcount != 1:
        db.rollback()
        fresh = db.get(IngestionJob, job_id)
        raise HTTPException(
            status_code=409,
            detail=f"Job is already {fresh.status if fresh else 'finished'}.",
        )
    other_active = db.scalar(
        select(func.count(IngestionJob.id)).where(
            IngestionJob.document_id == job.document_id,
            IngestionJob.id != job.id,
            IngestionJob.status.in_(("queued", "running")),
        )
    )
    doc = db.get(Document, job.document_id)
    if doc is not None and doc.status in PROCESSING_STATUSES and not other_active:
        doc.status = "failed"
        doc.stage_message = "Canceled"
        doc.error_message = "Indexing was canceled by an administrator."
        doc.updated_at = now
    record_audit(
        db,
        actor=actor,
        action="job.cancel",
        target_type="job",
        target_id=job.id,
        after={"document_id": job.document_id},
        request=request,
    )
    db.commit()
    return {"ok": True, "job_id": job.id, "status": "canceled"}


# --------------------------------------------------------------------------- storage hygiene


def _scan_storage(db: Session) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    storage = get_storage()
    doc_rows = db.execute(select(Document.id, Document.user_id, Document.title, Document.storage_key)).all()
    referenced = {row[3] for row in doc_rows if row[3]}
    orphan_files: list[dict[str, Any]] = []
    if isinstance(storage, LocalStorage):
        base = storage.base_dir
        if base.exists():
            for path in sorted(base.rglob("*")):
                if not path.is_file() or path.name.endswith(".tmp"):
                    continue
                key = path.relative_to(base).as_posix()
                if key not in referenced:
                    try:
                        size = path.stat().st_size
                    except Exception:
                        size = 0
                    orphan_files.append({"key": key, "size_bytes": size})
    missing_files: list[dict[str, Any]] = []
    for doc_id, user_id, title, storage_key in doc_rows:
        try:
            exists = storage.exists(storage_key) if storage_key else False
        except Exception:
            exists = False
        if not exists:
            missing_files.append(
                {
                    "document_id": doc_id,
                    "owner_id": user_id,
                    "title": title,
                    "storage_key": storage_key,
                }
            )
    return orphan_files, missing_files


@router.get("/storage/orphans")
def admin_storage_orphans(
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    orphan_files, missing_files = _scan_storage(db)
    return {
        "orphan_files": orphan_files,
        "missing_files": missing_files,
        "orphan_count": len(orphan_files),
        "missing_count": len(missing_files),
        "total_orphan_bytes": sum(item["size_bytes"] for item in orphan_files),
    }


@router.post("/storage/cleanup")
def admin_storage_cleanup(
    payload: StorageCleanupRequest,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_super_admin),
) -> dict[str, Any]:
    confirm_admin_credentials(actor, payload.password)
    storage = get_storage()
    deleted: list[str] = []
    skipped: list[str] = []
    for key in dict.fromkeys(payload.keys):
        if not key or key.startswith("/") or "\\" in key or ".." in key.split("/"):
            skipped.append(key)
            continue
        # Re-check DB reference right before deleting to minimize TOCTOU window.
        if db.scalar(select(Document.id).where(Document.storage_key == key).limit(1)) is not None:
            skipped.append(key)
            continue
        try:
            exists = storage.exists(key)
        except Exception:
            exists = False
        if not exists:
            skipped.append(key)
            continue
        try:
            storage.delete(key)
            deleted.append(key)
        except Exception:
            skipped.append(key)
    record_audit(
        db,
        actor=actor,
        action="storage.cleanup",
        target_type="storage",
        target_id="orphans",
        after={"deleted": deleted, "skipped": skipped},
        request=request,
    )
    db.commit()
    return {"ok": True, "deleted": deleted, "skipped": skipped, "deleted_count": len(deleted)}
