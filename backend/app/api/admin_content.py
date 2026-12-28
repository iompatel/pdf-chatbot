from __future__ import annotations

import logging
from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import Text, case, cast, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.api.deps import (
    enforce_rate_limit,
    ensure_can_manage_user,
    manageable_owner_clause,
    require_moderator,
)

logger = logging.getLogger(__name__)
from app.core.config import get_settings
from app.core.db import get_db
from app.core.sql_utils import json_array_contains
from app.core.storage import get_storage
from app.models import (
    Collection,
    Conversation,
    Document,
    DocumentChunk,
    IngestionJob,
    Message,
    QuizAttempt,
    SavedNote,
    User,
    utcnow,
)
from app.schemas import Preferences
from app.serializers import (
    collection_out,
    conversation_out,
    document_out,
    iso,
    message_out,
    saved_out,
    storage_used_bytes,
)
from app.services.audit import record_audit
from app.services.embeddings import get_embedder
from app.services.ingestion import PROCESSING_STATUSES, ingestion_manager
from app.services.limits import increment_usage, resolve_user_limits, serialize_sqlite_uploads
from app.services.parsers import (
    ALLOWED_CONTENT_TYPES,
    MIME_BY_EXTENSION,
    SUPPORTED_EXTENSIONS,
    extension_of,
    inspect_file,
    validate_magic,
)
from app.services.retrieval import (
    invalidate_retrieval_cache_for_users,
    workspace_member_user_ids,
)
from app.services.pdf_parser import PdfError
from app.services.quiz_generator import build_result
from app.core.sql_utils import like_pattern

router = APIRouter(prefix="/admin", tags=["admin-content"])


class AdminCollectionCreate(BaseModel):
    user_id: str
    name: str = Field(min_length=1, max_length=80)
    color: str = Field(default="#007AFF", pattern=r"^#[0-9A-Fa-f]{6}$")
    icon: str = Field(default="folder", max_length=32)
    parent_id: str | None = None
    is_smart: bool = False
    smart_rules_json: dict[str, Any] | None = None


class AdminCollectionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    color: str | None = Field(default=None, pattern=r"^#[0-9A-Fa-f]{6}$")
    icon: str | None = Field(default=None, max_length=32)
    parent_id: str | None = None
    is_smart: bool | None = None
    smart_rules_json: dict[str, Any] | None = None


class AdminConversationUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=240)
    is_pinned: bool | None = None
    is_archived: bool | None = None


class AdminIdsRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)


class AdminReindexBulkRequest(BaseModel):
    document_ids: list[str] | None = Field(default=None, max_length=500)
    failed: bool = False
    stale: bool = False


class AdminDocumentUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    tags: list[str] | None = Field(default=None, max_length=20)
    collection_id: str | None = Field(default=None, max_length=64)


class AdminSavedCreate(BaseModel):
    user_id: str
    title: str | None = Field(default=None, max_length=240)
    content: str = Field(min_length=1, max_length=40000)
    tags: list[str] = Field(default_factory=list, max_length=12)
    folder: str | None = Field(default=None, max_length=120)
    citations: list[dict[str, Any]] = Field(default_factory=list)


class AdminSavedUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=240)
    content: str | None = Field(default=None, max_length=40000)
    tags: list[str] | None = Field(default=None, max_length=12)
    folder: str | None = Field(default=None, max_length=120)
    citations: list[dict[str, Any]] | None = None


class AdminQuizUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=240)
    status: Literal["in_progress", "completed", "flagged"] | None = None
    flagged_question_ids: list[str] | None = Field(default=None, max_length=200)
    flag_note: str | None = Field(default=None, max_length=1000)


def _owner(user: User | None) -> dict[str, Any] | None:
    if user is None:
        return None
    return {"id": user.id, "email": user.email, "full_name": user.full_name, "role": user.role}


def _admin_doc(doc: Document, owner: User | None, collection_name: str | None = None) -> dict[str, Any]:
    data = document_out(doc, collection_name=collection_name)
    data["owner"] = _owner(owner)
    data["owner_id"] = doc.user_id
    return data


def _audit(db: Session, actor: User, action: str, target_type: str, target_id: str, request: Request, **kwargs: Any) -> None:
    record_audit(
        db,
        actor=actor,
        action=action,
        target_type=target_type,
        target_id=target_id,
        request=request,
        **kwargs,
    )


def _assert_can_manage_owner(db: Session, actor: User, user_id: str) -> User | None:
    owner = db.get(User, user_id)
    if owner is not None:
        ensure_can_manage_user(actor, owner)
    return owner


def _owner_tuple(user_id: str | None, email: str | None, full_name: str | None, role: str | None) -> dict[str, Any] | None:
    if user_id is None:
        return None
    return {"id": user_id, "email": email, "full_name": full_name, "role": role}


def _assert_many_manageable(db: Session, actor: User, user_ids: set[str]) -> None:
    if not user_ids or (actor.role or "user") == "super_admin":
        return
    owners = db.scalars(select(User).where(User.id.in_(user_ids))).all()
    for owner in owners:
        ensure_can_manage_user(actor, owner)


# =========================================================================== Documents


@router.get("/documents")
def admin_list_documents(
    search: str | None = Query(default=None, max_length=200),
    status_filter: str | None = Query(default=None, alias="status"),
    owner_id: str | None = Query(default=None),
    collection_id: str | None = Query(default=None),
    is_scanned: bool | None = Query(default=None),
    requires_password: bool | None = Query(default=None),
    embedding_model: str | None = Query(default=None),
    min_size: int | None = Query(default=None, ge=0),
    max_size: int | None = Query(default=None, ge=0),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    filters = []
    visibility = manageable_owner_clause(actor, Document.user_id)
    if visibility is not None:
        filters.append(visibility)
    has_search = bool(search and search.strip())
    if has_search:
        needle = like_pattern(search.strip())
        filters.append(
            or_(
                Document.title.ilike(needle, escape="\\"),
                Document.original_name.ilike(needle, escape="\\"),
                User.email.ilike(needle, escape="\\"),
                User.full_name.ilike(needle, escape="\\"),
            )
        )
    if status_filter and status_filter not in {"all", ""}:
        if status_filter == "processing":
            filters.append(Document.status.in_(PROCESSING_STATUSES))
        else:
            filters.append(Document.status == status_filter)
    if owner_id:
        filters.append(Document.user_id == owner_id)
    if collection_id:
        filters.append(Document.collection_id == collection_id)
    if is_scanned is not None:
        filters.append(Document.is_scanned.is_(is_scanned))
    if requires_password is not None:
        filters.append(Document.requires_password.is_(requires_password))
    if embedding_model:
        filters.append(Document.embedding_model == embedding_model)
    if min_size is not None:
        filters.append(Document.size_bytes >= min_size)
    if max_size is not None:
        filters.append(Document.size_bytes <= max_size)
    if date_from is not None:
        filters.append(Document.created_at >= datetime.combine(date_from, time.min))
    if date_to is not None:
        filters.append(Document.created_at < datetime.combine(date_to, time.min) + timedelta(days=1))
    count_stmt = select(func.count(Document.id))
    if has_search:
        count_stmt = count_stmt.outerjoin(User, User.id == Document.user_id)
    total = int(db.scalar(count_stmt.where(*filters)) or 0)
    rows = db.execute(
        select(Document, User.id, User.email, User.full_name, User.role, Collection.name)
        .outerjoin(User, User.id == Document.user_id)
        .outerjoin(Collection, Collection.id == Document.collection_id)
        .where(*filters)
        .order_by(Document.created_at.desc(), Document.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    api_prefix = get_settings().api_prefix.rstrip("/")
    items = []
    for doc, uid, uemail, ufull_name, urole, cname in rows:
        data = document_out(doc, collection_name=cname, api_prefix=api_prefix)
        data["owner"] = _owner_tuple(uid, uemail, ufull_name, urole)
        data["owner_id"] = doc.user_id
        items.append(data)
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.post("/documents", status_code=status.HTTP_201_CREATED)
@serialize_sqlite_uploads
def admin_upload_document(
    request: Request,
    files: list[UploadFile] = File(...),
    user_id: str = Form(...),
    collection_id: str | None = Form(default=None),
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="Target user not found.")
    ensure_can_manage_user(actor, target)
    collection_id_clean = (collection_id or "").strip() or None
    if collection_id_clean:
        col = db.get(Collection, collection_id_clean)
        if col is None or col.user_id != target.id:
            raise HTTPException(status_code=404, detail="Collection not found for this owner.")
    from sqlalchemy.exc import IntegrityError
    import hashlib
    from app.api.documents import _safe_filename, _title_from_filename

    limits = resolve_user_limits(db, target)
    storage = get_storage()
    items: list[dict[str, Any]] = []
    settings = get_settings()
    if len(files) > settings.max_files_per_batch:
        raise HTTPException(status_code=400, detail=f"Upload at most {settings.max_files_per_batch} files at a time.")
    for upload in files:
        filename = _safe_filename(upload.filename or "document.pdf")
        item: dict[str, Any] = {"filename": filename, "document": None, "error": None, "error_code": None}
        try:
            data = upload.file.read(limits["max_file_mb"] * 1024 * 1024 + 1)
        finally:
            try:
                upload.file.close()
            except Exception:
                pass
        if not data:
            item["error"] = "File is empty."
            item["error_code"] = "EMPTY_FILE"
            items.append(item)
            continue
        if len(data) > limits["max_file_mb"] * 1024 * 1024:
            item["error"] = f"File exceeds {limits['max_file_mb']} MB limit."
            item["error_code"] = "FILE_TOO_LARGE"
            items.append(item)
            continue
        ext = extension_of(filename)
        ctype = (upload.content_type or "").split(";")[0].strip().lower()
        if ext not in SUPPORTED_EXTENSIONS or ctype not in ALLOWED_CONTENT_TYPES:
            item["error"] = "Unsupported file type."
            item["error_code"] = "INVALID_TYPE"
            items.append(item)
            continue
        try:
            validate_magic(ext, data)
            meta = inspect_file(data, filename=filename)
        except PdfError as exc:
            item["error"] = str(exc)
            item["error_code"] = "INVALID_PDF"
            items.append(item)
            continue
        page_count = int(meta.get("page_count") or 0)
        requires_password = bool(meta.get("requires_password"))
        if page_count == 0 and not requires_password:
            item["error"] = "This file has no readable pages."
            item["error_code"] = "INVALID_PDF"
            items.append(item)
            continue
        if page_count > limits["max_pages"]:
            item["error"] = f"Exceeds {limits['max_pages']} page limit."
            item["error_code"] = "PAGE_LIMIT"
            items.append(item)
            continue
        sha = hashlib.sha256(data).hexdigest()
        if db.scalar(select(Document.id).where(Document.user_id == target.id, Document.sha256_hash == sha)):
            item["error"] = "Duplicate document for this user."
            item["error_code"] = "DUPLICATE"
            items.append(item)
            continue
        db.execute(select(User.id).where(User.id == target.id).with_for_update())
        if storage_used_bytes(db, target.id) + len(data) > limits["storage_quota_bytes"]:
            item["error"] = "Upload would exceed the user's storage quota."
            item["error_code"] = "QUOTA_EXCEEDED"
            items.append(item)
            continue
        key = ""
        doc: Document | None = None
        try:
            meta_title = str(meta.get("title") or "").strip()
            doc = Document(
                user_id=target.id,
                collection_id=collection_id_clean,
                title=(meta_title or _title_from_filename(filename))[:300],
                original_name=filename,
                storage_key="pending",
                sha256_hash=sha,
                size_bytes=len(data),
                page_count=page_count or None,
                tags=[],
            )
            db.add(doc)
            db.flush()
            key = f"{target.id}/{doc.id}{ext or '.pdf'}"
            doc.storage_key = key
            storage.save(key, data)
            if requires_password:
                doc.requires_password = True
                doc.status = "failed"
                doc.progress_pct = 0
                doc.stage_message = "Password required"
                doc.error_message = "This PDF is password-protected. Enter the password to unlock it."
            increment_usage(db, target.id, uploads=1)
            _audit(
                db,
                actor,
                "document.upload",
                "document",
                doc.id,
                request,
                after={
                    "title": doc.title,
                    "owner_id": target.id,
                    "filename": filename,
                    "requires_password": requires_password,
                },
            )
            db.commit()
            db.refresh(doc)
        except IntegrityError:
            db.rollback()
            if key:
                try:
                    storage.delete(key)
                except Exception:
                    pass
            item["error"] = "Duplicate document for this user."
            item["error_code"] = "DUPLICATE"
            items.append(item)
            continue
        except Exception:
            db.rollback()
            if key:
                try:
                    storage.delete(key)
                except Exception:
                    pass
            item["error"] = "Could not save this file. Please try again."
            item["error_code"] = "STORAGE_ERROR"
            items.append(item)
            continue

        if requires_password:
            item["error_code"] = "PASSWORD_REQUIRED"
            item["document"] = _admin_doc(doc, target)
            items.append(item)
            continue

        ingestion_manager.enqueue(doc.id)
        db.expire_all()
        fresh = db.get(Document, doc.id) or doc
        item["document"] = _admin_doc(fresh, target)
        items.append(item)
    return {"items": items, "uploaded": sum(1 for i in items if i["document"] and not i["error"])}


@router.post("/documents/reindex-bulk")
def admin_reindex_bulk(
    payload: AdminReindexBulkRequest,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    enforce_rate_limit(request, "admin:documents:reindex", 20, 3600, suffix=actor.id)
    visibility = manageable_owner_clause(actor, Document.user_id)
    if payload.document_ids is not None and not payload.failed and not payload.stale:
        docs = list(db.scalars(select(Document).where(Document.id.in_(payload.document_ids))).all())
        _assert_many_manageable(db, actor, {doc.user_id for doc in docs})
    else:
        ids: set[str] = set()
        if payload.document_ids:
            explicit_docs = list(
                db.scalars(select(Document).where(Document.id.in_(payload.document_ids))).all()
            )
            _assert_many_manageable(db, actor, {doc.user_id for doc in explicit_docs})
            ids.update(doc.id for doc in explicit_docs)
        if payload.failed:
            failed_stmt = select(Document.id).where(Document.status == "failed")
            if visibility is not None:
                failed_stmt = failed_stmt.where(visibility)
            ids.update(db.scalars(failed_stmt).all())
        if payload.stale:
            active_model = get_embedder().model_id
            has_stale_chunk = exists().where(
                DocumentChunk.document_id == Document.id,
                or_(DocumentChunk.embedding_model.is_(None), DocumentChunk.embedding_model != active_model),
            )
            stale_stmt = select(Document.id).where(
                Document.status == "ready",
                or_(
                    Document.embedding_model.is_(None),
                    Document.embedding_model != active_model,
                    has_stale_chunk,
                ),
            )
            if visibility is not None:
                stale_stmt = stale_stmt.where(visibility)
            ids.update(db.scalars(stale_stmt).all())
        docs = list(db.scalars(select(Document).where(Document.id.in_(ids))).all()) if ids else []
    storage = get_storage()
    to_enqueue: list[str] = []
    skipped = 0
    for doc in docs:
        if doc.status in PROCESSING_STATUSES or doc.requires_password:
            skipped += 1
            continue
        try:
            if not storage.exists(doc.storage_key):
                skipped += 1
                continue
        except Exception:
            skipped += 1
            continue
        to_enqueue.append(doc.id)
    _audit(
        db,
        actor,
        "document.reindex_bulk",
        "document",
        "bulk",
        request,
        after={"queued": len(to_enqueue), "skipped": skipped},
    )
    db.commit()
    queued = 0
    for doc_id in to_enqueue:
        if ingestion_manager.enqueue(doc_id):
            queued += 1
        else:
            skipped += 1
    return {"ok": True, "queued": queued, "skipped": skipped}


@router.post("/documents/bulk-delete")
def admin_bulk_delete_documents(
    payload: AdminIdsRequest,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    docs = list(db.scalars(select(Document).where(Document.id.in_(payload.ids))).all())
    _assert_many_manageable(db, actor, {doc.user_id for doc in docs})
    keys = [doc.storage_key for doc in docs]
    ids = [doc.id for doc in docs]
    affected = workspace_member_user_ids(db, [doc.workspace_id for doc in docs if doc.workspace_id])
    affected.update(doc.user_id for doc in docs)
    for doc in docs:
        db.delete(doc)
    _audit(db, actor, "document.bulk_delete", "document", "bulk", request, before={"ids": ids})
    db.commit()
    invalidate_retrieval_cache_for_users(affected)
    storage = get_storage()
    for key in keys:
        try:
            storage.delete(key)
        except Exception:
            logger.warning("Failed to delete storage object %s during bulk delete", key, exc_info=True)
    return {"ok": True, "deleted": len(docs)}


@router.get("/documents/{document_id}")
def admin_get_document(
    document_id: str,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    owner = _assert_can_manage_owner(db, actor, doc.user_id)
    collection = db.get(Collection, doc.collection_id) if doc.collection_id else None
    jobs = db.scalars(
        select(IngestionJob).where(IngestionJob.document_id == doc.id).order_by(IngestionJob.created_at.desc()).limit(20)
    ).all()
    return {
        "document": _admin_doc(doc, owner, collection.name if collection else None),
        "owner": _owner(owner),
        "chunk_count": int(doc.chunk_count or 0),
        "jobs": [
            {
                "id": j.id,
                "stage": j.stage,
                "status": j.status,
                "attempts": j.attempts,
                "progress_pct": j.progress_pct,
                "error_log": j.error_log,
                "started_at": iso(j.started_at),
                "finished_at": iso(j.finished_at),
                "created_at": iso(j.created_at),
            }
            for j in jobs
        ],
    }


@router.get("/documents/{document_id}/file")
def admin_download_document(
    document_id: str,
    request: Request,
    download: bool = Query(default=False),
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> StreamingResponse:
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    owner = db.get(User, doc.user_id)
    if owner is not None:
        ensure_can_manage_user(actor, owner)
    storage = get_storage()
    try:
        exists = storage.exists(doc.storage_key)
    except Exception:
        exists = False
    if not exists:
        raise HTTPException(status_code=404, detail="Stored file not found.")
    handle = storage.open(doc.storage_key)
    _audit(
        db,
        actor,
        "document.download",
        "document",
        doc.id,
        request,
        after={"owner_id": doc.user_id, "title": doc.title, "download": download},
    )
    db.commit()

    def iter_file():
        try:
            while True:
                chunk = handle.read(64 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                handle.close()
            except Exception:
                pass

    from urllib.parse import quote

    ext = extension_of(doc.original_name) or ".pdf"
    media_type = MIME_BY_EXTENSION.get(ext, "application/octet-stream")
    ascii_name = "".join(ch if ch.isalnum() or ch in "._- " else "_" for ch in doc.original_name) or f"document{ext}"
    disposition = "inline" if (not download and ext == ".pdf") else "attachment"
    headers = {
        "Content-Disposition": f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(doc.original_name)}",
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
    }
    return StreamingResponse(iter_file(), media_type=media_type, headers=headers)


@router.patch("/documents/{document_id}")
def admin_update_document(
    document_id: str,
    payload: AdminDocumentUpdate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    owner = db.get(User, doc.user_id)
    if owner is not None:
        ensure_can_manage_user(actor, owner)
    before = {"title": doc.title, "tags": list(doc.tags or []), "collection_id": doc.collection_id}
    fields = payload.model_fields_set
    if "title" in fields and payload.title is not None:
        title = " ".join(payload.title.split())
        if not title:
            raise HTTPException(status_code=422, detail="Title cannot be empty.")
        doc.title = title[:300]
    if "tags" in fields and payload.tags is not None:
        cleaned: list[str] = []
        for raw in payload.tags:
            tag = " ".join(str(raw).replace(",", " ").split())[:32]
            if tag and tag.lower() not in {t.lower() for t in cleaned}:
                cleaned.append(tag)
        doc.tags = cleaned[:20]
    if "collection_id" in fields:
        cid = (payload.collection_id or "").strip() or None
        if cid:
            col = db.get(Collection, cid)
            if col is None or col.user_id != doc.user_id:
                raise HTTPException(status_code=404, detail="Collection not found for the document owner.")
        doc.collection_id = cid
    doc.updated_at = utcnow()
    after = {"title": doc.title, "tags": list(doc.tags or []), "collection_id": doc.collection_id}
    _audit(db, actor, "document.update", "document", doc.id, request, before=before, after=after)
    db.commit()
    db.refresh(doc)
    owner = db.get(User, doc.user_id)
    return {"document": _admin_doc(doc, owner)}


@router.post("/documents/{document_id}/reindex")
def admin_reindex_document(
    document_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    doc = db.get(Document, document_id, with_for_update=True)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    _assert_can_manage_owner(db, actor, doc.user_id)
    if doc.status in PROCESSING_STATUSES:
        raise HTTPException(status_code=409, detail="Document is already being indexed.")
    if doc.requires_password:
        raise HTTPException(status_code=409, detail="Unlock the document before re-indexing.")
    _audit(db, actor, "document.reindex", "document", doc.id, request)
    db.commit()
    ingestion_manager.enqueue(doc.id)
    db.expire_all()
    fresh = db.get(Document, doc.id) or doc
    return {"document": _admin_doc(fresh, db.get(User, fresh.user_id))}


@router.delete("/documents/{document_id}")
def admin_delete_document(
    document_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    owner = db.get(User, doc.user_id)
    if owner is not None:
        ensure_can_manage_user(actor, owner)
    key = doc.storage_key
    affected = workspace_member_user_ids(db, [doc.workspace_id] if doc.workspace_id else [])
    affected.add(doc.user_id)
    _audit(
        db,
        actor,
        "document.delete",
        "document",
        doc.id,
        request,
        before={"title": doc.title, "owner_id": doc.user_id, "filename": doc.original_name},
    )
    db.delete(doc)
    db.commit()
    invalidate_retrieval_cache_for_users(affected)
    try:
        get_storage().delete(key)
    except Exception:
        logger.warning("Failed to delete storage object %s for deleted document %s", key, document_id, exc_info=True)
    return {"ok": True}


# =========================================================================== Collections


@router.get("/collections")
def admin_list_collections(
    search: str | None = Query(default=None, max_length=200),
    owner_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    filters = []
    visibility = manageable_owner_clause(actor, Collection.user_id)
    if visibility is not None:
        filters.append(visibility)
    has_search = bool(search and search.strip())
    if has_search:
        needle = like_pattern(search.strip())
        filters.append(or_(Collection.name.ilike(needle, escape="\\"), User.email.ilike(needle, escape="\\")))
    if owner_id:
        filters.append(Collection.user_id == owner_id)
    count_stmt = select(func.count(Collection.id)).join(User, User.id == Collection.user_id).where(*filters)
    total = int(db.scalar(count_stmt) or 0)
    rows = db.execute(
        select(Collection, User.id, User.email, User.full_name, User.role, func.count(Document.id))
        .join(User, User.id == Collection.user_id)
        .outerjoin(Document, Document.collection_id == Collection.id)
        .where(*filters)
        .group_by(Collection.id, User.id, User.email, User.full_name, User.role)
        .order_by(Collection.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    items = [
        collection_out(col, document_count=int(doc_count or 0))
        | {"owner": _owner_tuple(uid, uemail, ufull_name, urole)}
        for col, uid, uemail, ufull_name, urole, doc_count in rows
    ]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.post("/collections", status_code=status.HTTP_201_CREATED)
def admin_create_collection(
    payload: AdminCollectionCreate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    target = db.get(User, payload.user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="Owner not found.")
    ensure_can_manage_user(actor, target)
    parent_id = (payload.parent_id or "").strip() or None
    if parent_id:
        parent = db.get(Collection, parent_id)
        if parent is None or parent.user_id != target.id:
            raise HTTPException(status_code=404, detail="Parent collection not found.")
    if db.scalar(
        select(Collection.id).where(Collection.user_id == target.id, func.lower(Collection.name) == payload.name.lower())
    ):
        raise HTTPException(status_code=409, detail="Collection name already exists for this owner.")
    col = Collection(
        user_id=target.id,
        name=payload.name,
        color=payload.color.upper(),
        icon=payload.icon or "folder",
        parent_id=parent_id,
        is_smart=payload.is_smart,
        smart_rules_json=payload.smart_rules_json,
    )
    db.add(col)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Collection name already exists for this owner.")
    _audit(db, actor, "collection.create", "collection", col.id, request, after={"name": col.name, "owner_id": target.id})
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Collection name already exists for this owner.")
    db.refresh(col)
    return {"collection": collection_out(col) | {"owner": _owner(target)}}


@router.patch("/collections/{collection_id}")
def admin_update_collection(
    collection_id: str,
    payload: AdminCollectionUpdate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    col = db.get(Collection, collection_id)
    if col is None:
        raise HTTPException(status_code=404, detail="Collection not found.")
    owner = db.get(User, col.user_id)
    ensure_can_manage_user(actor, owner) if owner else None
    before = {
        "name": col.name,
        "color": col.color,
        "icon": col.icon,
        "parent_id": col.parent_id,
        "is_smart": col.is_smart,
    }
    fields = payload.model_fields_set
    if "name" in fields and payload.name:
        collision = db.scalar(
            select(Collection.id).where(
                Collection.user_id == col.user_id,
                Collection.id != col.id,
                func.lower(Collection.name) == payload.name.lower(),
            )
        )
        if collision:
            raise HTTPException(status_code=409, detail="Collection name already exists for this owner.")
        col.name = payload.name
    if "color" in fields and payload.color:
        col.color = payload.color.upper()
    if "icon" in fields and payload.icon:
        col.icon = payload.icon
    if "parent_id" in fields:
        from app.api.collections import _validate_parent

        col.parent_id = _validate_parent(db, col.user_id, payload.parent_id, self_id=col.id)
    if "is_smart" in fields and payload.is_smart is not None:
        col.is_smart = payload.is_smart
    if "smart_rules_json" in fields:
        col.smart_rules_json = payload.smart_rules_json
    _audit(
        db,
        actor,
        "collection.update",
        "collection",
        col.id,
        request,
        before=before,
        after={"name": col.name, "color": col.color, "icon": col.icon, "parent_id": col.parent_id, "is_smart": col.is_smart},
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Collection name already exists for this owner.")
    db.refresh(col)
    count = int(db.scalar(select(func.count(Document.id)).where(Document.collection_id == col.id)) or 0)
    return {"collection": collection_out(col, document_count=count) | {"owner": _owner(owner)}}


@router.delete("/collections/{collection_id}")
def admin_delete_collection(
    collection_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    col = db.get(Collection, collection_id)
    if col is None:
        raise HTTPException(status_code=404, detail="Collection not found.")
    owner = db.get(User, col.user_id)
    if owner is not None:
        ensure_can_manage_user(actor, owner)
    db.execute(update(Document).where(Document.collection_id == col.id).values(collection_id=None))
    # Never widen a collection-scoped chat to scope_mode="all" on collection delete.
    db.execute(
        update(Conversation)
        .where(Conversation.collection_id == col.id)
        .values(collection_id=None)
    )
    _audit(db, actor, "collection.delete", "collection", col.id, request, before={"name": col.name, "owner_id": col.user_id})
    db.delete(col)
    db.commit()
    return {"ok": True}


# =========================================================================== Conversations


@router.get("/conversations")
def admin_list_conversations(
    search: str | None = Query(default=None, max_length=200),
    owner_id: str | None = Query(default=None),
    scope_mode: str | None = Query(default=None),
    is_pinned: bool | None = Query(default=None),
    is_archived: bool | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    filters = []
    visibility = manageable_owner_clause(actor, Conversation.user_id)
    if visibility is not None:
        filters.append(visibility)
    if search and search.strip():
        needle = like_pattern(search.strip())
        filters.append(
            or_(
                Conversation.title.ilike(needle, escape="\\"),
                User.email.ilike(needle, escape="\\"),
                User.full_name.ilike(needle, escape="\\"),
            )
        )
    if owner_id:
        filters.append(Conversation.user_id == owner_id)
    if scope_mode:
        filters.append(Conversation.scope_mode == scope_mode)
    if is_pinned is not None:
        filters.append(Conversation.is_pinned.is_(is_pinned))
    if is_archived is not None:
        filters.append(Conversation.is_archived.is_(is_archived))
    total = int(
        db.scalar(
            select(func.count(Conversation.id)).join(User, User.id == Conversation.user_id).where(*filters)
        )
        or 0
    )
    rows = db.execute(
        select(Conversation, User.id, User.email, User.full_name, User.role)
        .join(User, User.id == Conversation.user_id)
        .where(*filters)
        .order_by(Conversation.last_msg_at.desc(), Conversation.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    conv_ids = [conv.id for conv, *_ in rows]
    msg_stats: dict[str, tuple[int, int]] = {}
    if conv_ids:
        stat_rows = db.execute(
            select(
                Message.conversation_id,
                func.count(Message.id),
                func.coalesce(func.sum(case((Message.low_confidence.is_(True), 1), else_=0)), 0),
            )
            .where(Message.conversation_id.in_(conv_ids))
            .group_by(Message.conversation_id)
        ).all()
        msg_stats = {cid: (int(total_c or 0), int(low_c or 0)) for cid, total_c, low_c in stat_rows}
    items = []
    for conv, uid, uemail, ufull_name, urole in rows:
        total_c, low_c = msg_stats.get(conv.id, (0, 0))
        card = conversation_out(conv, message_count=total_c)
        card["low_confidence_count"] = low_c
        card["owner"] = _owner_tuple(uid, uemail, ufull_name, urole)
        items.append(card)
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.post("/conversations/bulk-delete")
def admin_bulk_delete_conversations(
    payload: AdminIdsRequest,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    convs = list(db.scalars(select(Conversation).where(Conversation.id.in_(payload.ids))).all())
    _assert_many_manageable(db, actor, {conv.user_id for conv in convs})
    ids = [c.id for c in convs]
    for conv in convs:
        db.delete(conv)
    _audit(db, actor, "conversation.bulk_delete", "conversation", "bulk", request, before={"ids": ids})
    db.commit()
    return {"ok": True, "deleted": len(convs)}


@router.get("/conversations/{conversation_id}")
def admin_get_conversation(
    conversation_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    conv = db.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    owner = _assert_can_manage_owner(db, actor, conv.user_id)
    msgs = list(
        db.scalars(
            select(Message)
            .options(selectinload(Message.citations))
            .where(Message.conversation_id == conv.id)
            .order_by(Message.created_at.asc(), Message.id.asc())
        ).all()
    )
    _audit(db, actor, "conversation.inspect", "conversation", conv.id, request, after={"owner_id": conv.user_id})
    db.commit()
    return {
        "conversation": conversation_out(
            conv, message_count=len(msgs), last_message=(msgs[-1].content[:160] if msgs else None)
        )
        | {"owner": _owner(owner)},
        "messages": [message_out(m) for m in msgs],
    }


@router.patch("/conversations/{conversation_id}")
def admin_update_conversation(
    conversation_id: str,
    payload: AdminConversationUpdate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    conv = db.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    _assert_can_manage_owner(db, actor, conv.user_id)
    before = {"title": conv.title, "is_pinned": conv.is_pinned, "is_archived": conv.is_archived}
    fields = payload.model_fields_set
    if "title" in fields and payload.title:
        conv.title = " ".join(payload.title.split())[:240]
    if "is_pinned" in fields and payload.is_pinned is not None:
        conv.is_pinned = payload.is_pinned
    if "is_archived" in fields and payload.is_archived is not None:
        conv.is_archived = payload.is_archived
    conv.updated_at = utcnow()
    _audit(
        db,
        actor,
        "conversation.update",
        "conversation",
        conv.id,
        request,
        before=before,
        after={"title": conv.title, "is_pinned": conv.is_pinned, "is_archived": conv.is_archived},
    )
    db.commit()
    db.refresh(conv)
    return {"conversation": conversation_out(conv) | {"owner": _owner(db.get(User, conv.user_id))}}


@router.delete("/conversations/{conversation_id}")
def admin_delete_conversation(
    conversation_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    conv = db.get(Conversation, conversation_id)
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    _assert_can_manage_owner(db, actor, conv.user_id)
    _audit(db, actor, "conversation.delete", "conversation", conv.id, request, before={"title": conv.title, "owner_id": conv.user_id})
    db.delete(conv)
    db.commit()
    return {"ok": True}


# =========================================================================== Saved Notes


@router.get("/saved")
def admin_list_saved(
    search: str | None = Query(default=None, max_length=200),
    owner_id: str | None = Query(default=None),
    tag: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    filters = []
    visibility = manageable_owner_clause(actor, SavedNote.user_id)
    if visibility is not None:
        filters.append(visibility)
    if search and search.strip():
        needle = like_pattern(search.strip())
        filters.append(
            or_(
                SavedNote.title.ilike(needle, escape="\\"),
                SavedNote.content.ilike(needle, escape="\\"),
                User.email.ilike(needle, escape="\\"),
            )
        )
    if owner_id:
        filters.append(SavedNote.user_id == owner_id)
    if tag and tag.strip():
        filters.append(json_array_contains(SavedNote.tags, tag.strip(), dialect_name=db.get_bind().dialect.name))
    total = int(
        db.scalar(
            select(func.count(SavedNote.id)).join(User, User.id == SavedNote.user_id).where(*filters)
        )
        or 0
    )
    rows = db.execute(
        select(SavedNote, User.id, User.email, User.full_name, User.role)
        .join(User, User.id == SavedNote.user_id)
        .where(*filters)
        .order_by(SavedNote.updated_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    items = [
        saved_out(note) | {"owner": _owner_tuple(uid, uemail, ufull_name, urole)}
        for note, uid, uemail, ufull_name, urole in rows
    ]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


@router.post("/saved", status_code=status.HTTP_201_CREATED)
def admin_create_saved(
    payload: AdminSavedCreate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    target = db.get(User, payload.user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="Owner not found.")
    ensure_can_manage_user(actor, target)
    note = SavedNote(
        user_id=target.id,
        title=(payload.title or "Admin note")[:240],
        content=payload.content.strip(),
        tags=payload.tags,
        folder=(payload.folder or "").strip() or None,
        citations_json=payload.citations,
    )
    db.add(note)
    db.flush()
    _audit(db, actor, "saved_note.create", "saved_note", note.id, request, after={"title": note.title, "owner_id": target.id})
    db.commit()
    db.refresh(note)
    return {"note": saved_out(note) | {"owner": _owner(target)}}


@router.get("/saved/{note_id}")
def admin_get_saved(
    note_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    note = db.get(SavedNote, note_id)
    if note is None:
        raise HTTPException(status_code=404, detail="Saved note not found.")
    owner = db.get(User, note.user_id)
    if owner is not None:
        ensure_can_manage_user(actor, owner)
    _audit(db, actor, "saved_note.inspect", "saved_note", note.id, request, after={"owner_id": note.user_id})
    db.commit()
    return {"note": saved_out(note) | {"owner": _owner(owner)}}


@router.patch("/saved/{note_id}")
def admin_update_saved(
    note_id: str,
    payload: AdminSavedUpdate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    note = db.get(SavedNote, note_id)
    if note is None:
        raise HTTPException(status_code=404, detail="Saved note not found.")
    owner = db.get(User, note.user_id)
    if owner is not None:
        ensure_can_manage_user(actor, owner)
    before = {"title": note.title, "content": note.content[:200], "tags": list(note.tags or []), "folder": note.folder}
    fields = payload.model_fields_set
    if "title" in fields and payload.title is not None:
        note.title = " ".join(payload.title.split())[:240] or note.title
    if "content" in fields and payload.content is not None:
        note.content = payload.content
    if "tags" in fields and payload.tags is not None:
        note.tags = payload.tags
    if "folder" in fields:
        note.folder = (payload.folder or "").strip()[:120] or None
    if "citations" in fields and payload.citations is not None:
        note.citations_json = payload.citations
    note.updated_at = utcnow()
    _audit(db, actor, "saved_note.update", "saved_note", note.id, request, before=before, after={"title": note.title, "folder": note.folder})
    db.commit()
    db.refresh(note)
    return {"note": saved_out(note) | {"owner": _owner(db.get(User, note.user_id))}}


@router.delete("/saved/{note_id}")
def admin_delete_saved(
    note_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    note = db.get(SavedNote, note_id)
    if note is None:
        raise HTTPException(status_code=404, detail="Saved note not found.")
    owner = db.get(User, note.user_id)
    if owner is not None:
        ensure_can_manage_user(actor, owner)
    _audit(db, actor, "saved_note.delete", "saved_note", note.id, request, before={"title": note.title, "owner_id": note.user_id})
    db.delete(note)
    db.commit()
    return {"ok": True}


# =========================================================================== Quizzes


def _quiz_out(attempt: QuizAttempt, owner: User | None) -> dict[str, Any]:
    cfg = attempt.config or {}
    return {
        "id": attempt.id,
        "title": attempt.title,
        "owner": _owner(owner),
        "owner_id": attempt.user_id,
        "status": attempt.status,
        "score": int(attempt.score or 0),
        "total": int(attempt.total or len(attempt.questions or [])),
        "percentage": float(attempt.percentage or 0.0),
        "question_count": len(attempt.questions or []),
        "difficulty": cfg.get("difficulty", "medium"),
        "question_type": cfg.get("question_type", "mcq"),
        "config": cfg,
        "flagged_question_ids": cfg.get("flagged_question_ids", []),
        "flag_note": cfg.get("flag_note"),
        "started_at": iso(attempt.started_at),
        "completed_at": iso(attempt.completed_at),
    }


@router.get("/quizzes")
def admin_list_quizzes(
    search: str | None = Query(default=None, max_length=200),
    owner_id: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    min_score: float | None = Query(default=None, ge=0, le=100),
    max_score: float | None = Query(default=None, ge=0, le=100),
    difficulty: str | None = Query(default=None),
    question_type: str | None = Query(default=None),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    filters = []
    visibility = manageable_owner_clause(actor, QuizAttempt.user_id)
    if visibility is not None:
        filters.append(visibility)
    if search and search.strip():
        needle = like_pattern(search.strip())
        filters.append(or_(QuizAttempt.title.ilike(needle, escape="\\"), User.email.ilike(needle, escape="\\")))
    if owner_id:
        filters.append(QuizAttempt.user_id == owner_id)
    if status_filter and status_filter not in {"all", ""}:
        filters.append(QuizAttempt.status == status_filter)
    if min_score is not None:
        filters.append(QuizAttempt.percentage >= min_score)
    if max_score is not None:
        filters.append(QuizAttempt.percentage <= max_score)
    dialect = db.get_bind().dialect.name
    if difficulty:
        if dialect == "postgresql":
            filters.append(QuizAttempt.config.op("->>")("difficulty") == difficulty)
        else:
            filters.append(func.json_extract(QuizAttempt.config, "$.difficulty") == difficulty)
    if question_type:
        if dialect == "postgresql":
            filters.append(QuizAttempt.config.op("->>")("question_type") == question_type)
        else:
            filters.append(func.json_extract(QuizAttempt.config, "$.question_type") == question_type)
    total = int(
        db.scalar(
            select(func.count(QuizAttempt.id)).join(User, User.id == QuizAttempt.user_id).where(*filters)
        )
        or 0
    )
    rows = db.execute(
        select(QuizAttempt, User.id, User.email, User.full_name, User.role)
        .join(User, User.id == QuizAttempt.user_id)
        .where(*filters)
        .order_by(QuizAttempt.started_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    items = []
    for attempt, uid, uemail, ufull_name, urole in rows:
        cfg = attempt.config or {}
        items.append(
            {
                "id": attempt.id,
                "title": attempt.title,
                "owner": _owner_tuple(uid, uemail, ufull_name, urole),
                "owner_id": attempt.user_id,
                "status": attempt.status,
                "score": int(attempt.score or 0),
                "total": int(attempt.total or len(attempt.questions or [])),
                "percentage": float(attempt.percentage or 0.0),
                "question_count": len(attempt.questions or []),
                "difficulty": cfg.get("difficulty", "medium"),
                "question_type": cfg.get("question_type", "mcq"),
                "config": cfg,
                "flagged_question_ids": cfg.get("flagged_question_ids", []),
                "flag_note": cfg.get("flag_note"),
                "started_at": iso(attempt.started_at),
                "completed_at": iso(attempt.completed_at),
            }
        )
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/quizzes/{quiz_id}")
def admin_get_quiz(
    quiz_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    attempt = db.get(QuizAttempt, quiz_id)
    if attempt is None:
        raise HTTPException(status_code=404, detail="Quiz not found.")
    owner = _assert_can_manage_owner(db, actor, attempt.user_id)
    _audit(db, actor, "quiz.inspect", "quiz", attempt.id, request, after={"owner_id": attempt.user_id})
    db.commit()
    result = None
    if attempt.status == "completed":
        result = build_result(attempt.id, attempt.questions or [], attempt.answers or {}, 0)
        result["score"] = int(attempt.score or 0)
        result["percentage"] = float(attempt.percentage or 0.0)
    return {
        "quiz": _quiz_out(attempt, owner),
        "owner": _owner(owner),
        "questions": attempt.questions or [],
        "answers": attempt.answers or {},
        "result": result,
    }


@router.patch("/quizzes/{quiz_id}")
def admin_update_quiz(
    quiz_id: str,
    payload: AdminQuizUpdate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    attempt = db.get(QuizAttempt, quiz_id)
    if attempt is None:
        raise HTTPException(status_code=404, detail="Quiz not found.")
    _assert_can_manage_owner(db, actor, attempt.user_id)
    before = {"title": attempt.title, "status": attempt.status, "config": dict(attempt.config or {})}
    fields = payload.model_fields_set
    if "title" in fields and payload.title:
        attempt.title = " ".join(payload.title.split())[:240]
    if "status" in fields and payload.status:
        attempt.status = payload.status
    cfg = dict(attempt.config or {})
    if "flagged_question_ids" in fields and payload.flagged_question_ids is not None:
        cfg["flagged_question_ids"] = payload.flagged_question_ids
    if "flag_note" in fields:
        cfg["flag_note"] = payload.flag_note
    attempt.config = cfg
    _audit(
        db,
        actor,
        "quiz.update",
        "quiz",
        attempt.id,
        request,
        before=before,
        after={"title": attempt.title, "status": attempt.status, "flagged_question_ids": cfg.get("flagged_question_ids", [])},
    )
    db.commit()
    db.refresh(attempt)
    return {"quiz": _quiz_out(attempt, db.get(User, attempt.user_id))}


@router.delete("/quizzes/{quiz_id}")
def admin_delete_quiz(
    quiz_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_moderator),
) -> dict[str, Any]:
    attempt = db.get(QuizAttempt, quiz_id)
    if attempt is None:
        raise HTTPException(status_code=404, detail="Quiz not found.")
    _assert_can_manage_owner(db, actor, attempt.user_id)
    _audit(db, actor, "quiz.delete", "quiz", attempt.id, request, before={"title": attempt.title, "owner_id": attempt.user_id})
    db.delete(attempt)
    db.commit()
    return {"ok": True}
