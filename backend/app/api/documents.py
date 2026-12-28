from __future__ import annotations

import asyncio
import hashlib
import hmac
import re
import tempfile
import threading
import time
import zipfile
from collections.abc import Iterator
from typing import Any
from urllib.parse import quote, unquote, urljoin, urlparse

import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy import delete as sa_delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import enforce_rate_limit, get_current_user
from app.core.config import get_settings
from app.core.db import SessionLocal, get_db
from app.core.security import ACCESS_COOKIE, decode_access_token, hash_token
from app.core.sql_utils import json_array_contains, like_pattern
from app.core.sse import SSE_HEADERS, sse_comment, sse_line
from app.core.storage import get_storage
from app.models import ApiKey, Collection, Document, IngestionJob, User, UserSession, Workspace, WorkspaceMember, utcnow
from app.schemas import (
    DocumentBulkRequest,
    DocumentUpdateRequest,
    DocumentZipRequest,
    ImportUrlRequest,
    UnlockDocumentRequest,
)
from app.serializers import PROCESSING_STATUSES, document_out, storage_used_bytes
from app.services.access import accessible_documents_clause
from app.services.ingestion import PROCESSING_STATUSES as INGEST_PROCESSING
from app.services.ingestion import ingestion_manager
from app.services.limits import _sqlite_upload_lock, increment_usage, resolve_user_limits, serialize_sqlite_uploads
from app.services.parsers import (
    ALLOWED_CONTENT_TYPES,
    MIME_BY_EXTENSION,
    SUPPORTED_EXTENSIONS,
    extension_of,
    inspect_file,
    validate_magic,
)
from app.services.pdf_parser import PdfError
from app.services.url_safety import pin_public_url

router = APIRouter(prefix="/documents", tags=["documents"])

MAX_BULK_ZIP_BYTES = 500 * 1024 * 1024
MAX_SSE_STREAMS_PER_USER = 5
_UPLOAD_READ_CHUNK_BYTES = 1024 * 1024
_sse_lock = threading.Lock()
_sse_active_streams: dict[str, int] = {}


def _read_upload_bounded(upload: UploadFile, max_bytes: int, *, precheck_ext: str, precheck_content_type: str) -> tuple[bytes, str | None, str | None]:
    """Stream upload in chunks up to max_bytes + 1, rejecting invalid types before reading large bodies."""
    first = upload.file.read(1)
    if not first:
        return b"", "EMPTY_FILE", "This file is empty."
    if precheck_ext not in SUPPORTED_EXTENSIONS:
        return (
            b"",
            "INVALID_TYPE",
            "Unsupported file type. Upload PDF, DOCX, PPTX, TXT, MD, CSV, or XLSX files.",
        )
    if precheck_content_type not in ALLOWED_CONTENT_TYPES:
        return b"", "INVALID_TYPE", "Unsupported file type."
    parts: list[bytes] = [first]
    total = len(first)
    while True:
        chunk = upload.file.read(min(_UPLOAD_READ_CHUNK_BYTES, max_bytes + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            return b"", "FILE_TOO_LARGE", None
        parts.append(chunk)
    return b"".join(parts), None, None


def _cancel_active_jobs(db: Session, doc_ids: list[str]) -> None:
    if not doc_ids:
        return
    now = utcnow()
    db.execute(
        update(IngestionJob)
        .where(
            IngestionJob.document_id.in_(doc_ids),
            IngestionJob.status.in_(("queued", "running")),
        )
        .values(
            status="canceled",
            stage="canceled",
            finished_at=now,
            error_log="Document deleted",
        )
    )


def _prepare_delete_documents(db: Session, user_id: str, docs: list[Document]) -> None:
    """Cancel active jobs and promote prior versions (keeping version chains intact) before deletion."""
    if not docs:
        return
    deleting_ids = {d.id for d in docs}
    _cancel_active_jobs(db, list(deleting_ids))

    roots: set[str] = set()
    for doc in docs:
        roots.add(doc.parent_document_id or doc.id)

    for root_id in roots:
        survivors = list(
            db.scalars(
                select(Document)
                .where(
                    Document.user_id == user_id,
                    Document.id.notin_(deleting_ids),
                    or_(Document.id == root_id, Document.parent_document_id == root_id),
                )
                .order_by(Document.version.asc(), Document.created_at.asc(), Document.id.asc())
            ).all()
        )
        if not survivors:
            continue
        if root_id in deleting_ids:
            new_root = survivors[0]
            new_root.parent_document_id = None
            for sibling in survivors[1:]:
                sibling.parent_document_id = new_root.id
        if not any(s.is_latest for s in survivors):
            preferred = [s for s in survivors if not s.requires_password]
            pool = preferred if preferred else survivors
            winner = max(pool, key=lambda s: (int(s.version or 1), s.created_at, s.id))
            winner.is_latest = True
            for other in survivors:
                if other.id != winner.id and other.is_latest:
                    other.is_latest = False
    db.flush()
    from app.services.events import publish_event
    from app.services.retrieval import invalidate_retrieval_cache_for_workspace

    invalidate_retrieval_cache_for_workspace(
        db, [d.workspace_id for d in docs if d.workspace_id], extra_user_ids={user_id}
    )
    publish_event(user_id, "document.updated", {"action": "deleted", "document_ids": list(deleting_ids)})


def _safe_filename(raw: str | None) -> str:
    name = (raw or "").replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip().strip(".")
    if not name:
        name = "document.pdf"
    if len(name) > 280:
        stem, dot, ext = name.rpartition(".")
        name = (stem[:270] + dot + ext[:10]) if dot else name[:280]
    return name


def _title_from_filename(filename: str) -> str:
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    stem = re.sub(r"[_]+", " ", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" -–—")
    if not stem:
        return "Untitled Document"
    return stem[:300]


def _get_doc(db: Session, user_id: str, document_id: str, *, allow_workspace: bool = False) -> Document:
    doc = db.get(Document, document_id)
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")
    if doc.user_id != user_id:
        if allow_workspace and doc.workspace_id:
            member = db.get(WorkspaceMember, {"workspace_id": doc.workspace_id, "user_id": user_id})
            workspace = db.get(Workspace, doc.workspace_id)
            if member is not None and workspace is not None and not workspace.is_suspended:
                return doc
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")
    return doc


def _collection_names(db: Session, user_id: str) -> dict[str, str]:
    rows = db.execute(select(Collection.id, Collection.name).where(Collection.user_id == user_id)).all()
    return {row[0]: row[1] for row in rows}


def _serialize(db: Session, doc: Document, names: dict[str, str] | None = None) -> dict[str, Any]:
    if names is None:
        names = _collection_names(db, doc.user_id)
    return document_out(doc, collection_name=names.get(doc.collection_id) if doc.collection_id else None)


def _clean_tags(tags: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in tags:
        tag = " ".join(str(raw).replace(",", " ").split()).strip()[:32]
        if not tag:
            continue
        key = tag.lower()
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(tag)
        if len(cleaned) >= 20:
            break
    return cleaned


@router.post("/upload", status_code=status.HTTP_201_CREATED)
@serialize_sqlite_uploads
def upload_documents(
    request: Request,
    files: list[UploadFile] = File(...),
    collection_id: str | None = Form(default=None),
    parent_document_id: str | None = Form(default=None),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    settings = get_settings()
    enforce_rate_limit(request, "docs:upload", 120, 3600, suffix=user.id)
    if not files:
        raise HTTPException(status_code=400, detail="Choose at least one file to upload.")
    if len(files) > settings.max_files_per_batch:
        raise HTTPException(
            status_code=400,
            detail=f"You can upload up to {settings.max_files_per_batch} files at a time.",
        )
    target_collection = (collection_id or "").strip() or None
    if target_collection:
        collection = db.get(Collection, target_collection)
        if collection is None or collection.user_id != user.id:
            raise HTTPException(status_code=404, detail="Collection not found.")
    parent_doc: Document | None = None
    if parent_document_id:
        parent_doc = db.get(Document, parent_document_id)
        if parent_doc is None or parent_doc.user_id != user.id:
            raise HTTPException(status_code=404, detail="Parent document not found.")

    limits = resolve_user_limits(db, user)
    storage = get_storage()
    names = _collection_names(db, user.id)
    items: list[dict[str, Any]] = []
    limit_mb = limits["max_file_mb"]
    max_bytes = limit_mb * 1024 * 1024
    quota_bytes = limits["storage_quota_bytes"]
    quota_mb = max(1, round(quota_bytes / (1024 * 1024)))

    for upload in files:
        original_raw = upload.filename or "document.pdf"
        filename = _safe_filename(original_raw)
        ext = extension_of(filename)
        item: dict[str, Any] = {
            "filename": filename,
            "document": None,
            "duplicate": False,
            "error": None,
            "error_code": None,
        }
        content_type = (upload.content_type or "").split(";")[0].strip().lower()
        try:
            data, read_err_code, read_err_msg = _read_upload_bounded(
                upload,
                max_bytes,
                precheck_ext=ext,
                precheck_content_type=content_type,
            )
        finally:
            try:
                upload.file.close()
            except Exception:
                pass

        def fail(code: str, message: str) -> None:
            item["error"] = message
            item["error_code"] = code
            items.append(item)

        if read_err_code == "FILE_TOO_LARGE":
            fail("FILE_TOO_LARGE", f"“{filename}” is larger than the {limit_mb} MB per-file limit.")
            continue
        if read_err_code is not None:
            fail(read_err_code, read_err_msg or "Invalid file.")
            continue
        try:
            validate_magic(ext, data)
            meta = inspect_file(data, filename=filename)
        except PdfError as exc:
            fail("INVALID_PDF", str(exc))
            continue
        page_count = int(meta.get("page_count") or 0)
        requires_password = bool(meta.get("requires_password"))
        if page_count == 0 and not requires_password:
            fail("INVALID_PDF", "This file has no readable pages.")
            continue
        if page_count > limits["max_pages"]:
            fail(
                "PAGE_LIMIT",
                f"“{filename}” has {page_count} pages, above the {limits['max_pages']}-page limit.",
            )
            continue
        sha = hashlib.sha256(data).hexdigest()
        existing = db.scalar(select(Document).where(Document.user_id == user.id, Document.sha256_hash == sha))
        if existing is not None:
            item["duplicate"] = True
            item["document"] = _serialize(db, existing, names)
            items.append(item)
            continue
        # Serialize quota checks per user on databases with row locking.
        db.execute(select(User.id).where(User.id == user.id).with_for_update())
        used = storage_used_bytes(db, user.id)
        if used + len(data) > quota_bytes:
            fail(
                "QUOTA_EXCEEDED",
                f"Uploading “{filename}” would exceed your {quota_mb} MB storage quota. Delete some files or upgrade your plan.",
            )
            continue

        doc: Document | None = None
        key = ""
        parent_root_id: str | None = None
        try:
            meta_title = str(meta.get("title") or "").strip()
            version = 1
            if parent_doc is not None:
                parent_root_id = parent_doc.parent_document_id or parent_doc.id
                max_ver = db.scalar(
                    select(func.max(Document.version)).where(
                        Document.user_id == user.id,
                        or_(Document.id == parent_root_id, Document.parent_document_id == parent_root_id),
                    )
                )
                version = max(int(parent_doc.version or 1), int(max_ver or 1)) + 1
            doc = Document(
                user_id=user.id,
                collection_id=target_collection or (parent_doc.collection_id if parent_doc else None),
                title=(meta_title or _title_from_filename(filename))[:300],
                original_name=filename,
                storage_key="pending",
                sha256_hash=sha,
                size_bytes=len(data),
                page_count=page_count or None,
                tags=list(parent_doc.tags or []) if parent_doc else [],
                version=version,
                parent_document_id=parent_root_id,
                is_latest=True,
            )
            db.add(doc)
            db.flush()
            key = f"{user.id}/{doc.id}{ext}"
            doc.storage_key = key
            storage.save(key, data)
            if requires_password:
                doc.requires_password = True
                doc.status = "failed"
                doc.progress_pct = 0
                doc.stage_message = "Password required"
                doc.error_message = "This PDF is password-protected. Enter the password to unlock it."
                if parent_root_id:
                    doc.is_latest = False
                increment_usage(db, user.id, uploads=1)
                db.commit()
                db.refresh(doc)
                item["error_code"] = "PASSWORD_REQUIRED"
                item["document"] = _serialize(db, doc, names)
                items.append(item)
                continue
            if parent_root_id:
                db.execute(
                    update(Document)
                    .where(
                        Document.user_id == user.id,
                        Document.id != doc.id,
                        or_(Document.id == parent_root_id, Document.parent_document_id == parent_root_id),
                    )
                    .values(is_latest=False)
                )
            increment_usage(db, user.id, uploads=1)
            db.commit()
        except IntegrityError:
            db.rollback()
            if key:
                try:
                    storage.delete(key)
                except Exception:
                    pass
            existing_doc = db.scalar(
                select(Document).where(Document.user_id == user.id, Document.sha256_hash == sha)
            )
            if existing_doc is not None:
                item["duplicate"] = True
                item["document"] = _serialize(db, existing_doc, names)
                items.append(item)
                continue
            fail("STORAGE_ERROR", "Could not save this file. Please try again.")
            continue
        except Exception:
            db.rollback()
            if key:
                try:
                    storage.delete(key)
                except Exception:
                    pass
            fail("STORAGE_ERROR", "Could not save this file. Please try again.")
            continue

        ingestion_manager.enqueue(doc.id)
        db.expire_all()
        fresh = db.get(Document, doc.id)
        item["document"] = _serialize(db, fresh or doc, names)
        items.append(item)

    duplicated = sum(1 for i in items if i["duplicate"])
    failed = sum(1 for i in items if i["error"])
    uploaded = len(items) - duplicated - failed
    return {"items": items, "uploaded": uploaded, "duplicates": duplicated, "failed": failed}


def _store_admin_or_user_document(
    db: Session,
    user: User,
    *,
    filename: str,
    data: bytes,
    collection_id: str | None = None,
    title: str | None = None,
    page_count: int = 0,
    requires_password: bool = False,
) -> Document:
    """Create a document row + stored file and increment usage atomically."""
    storage = get_storage()
    ext = extension_of(filename) or ".pdf"
    sha = hashlib.sha256(data).hexdigest()
    doc = Document(
        user_id=user.id,
        collection_id=collection_id,
        title=(title or _title_from_filename(filename))[:300],
        original_name=filename,
        storage_key="pending",
        sha256_hash=sha,
        size_bytes=len(data),
        page_count=page_count or None,
        tags=[],
    )
    if requires_password:
        doc.requires_password = True
        doc.status = "failed"
        doc.progress_pct = 0
        doc.stage_message = "Password required"
        doc.error_message = "This PDF is password-protected. Enter the password to unlock it."
    db.add(doc)
    db.flush()
    key = f"{user.id}/{doc.id}{ext}"
    doc.storage_key = key
    try:
        storage.save(key, data)
        increment_usage(db, user.id, uploads=1)
        db.commit()
    except Exception:
        db.rollback()
        try:
            storage.delete(key)
        except Exception:
            pass
        raise
    db.refresh(doc)
    return doc


@router.post("/import-url", status_code=status.HTTP_201_CREATED)
def import_document_from_url(
    payload: ImportUrlRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Import a document from a public URL with strict SSRF protections."""
    settings = get_settings()
    enforce_rate_limit(request, "docs:import-url", 30, 3600, suffix=user.id)
    limits = resolve_user_limits(db, user)
    target_collection = (payload.collection_id or "").strip() or None
    if target_collection:
        collection = db.get(Collection, target_collection)
        if collection is None or collection.user_id != user.id:
            raise HTTPException(status_code=404, detail="Collection not found.")
    current_url = payload.url.strip()
    max_bytes = min(settings.url_import_max_bytes, limits["max_file_mb"] * 1024 * 1024)
    hop_timeout = float(settings.url_import_timeout_s)
    deadline = time.monotonic() + max(5.0, hop_timeout * 2)
    data = b""
    final_url = current_url
    content_type = ""
    disposition_name: str | None = None
    for _hop in range(4):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise HTTPException(status_code=408, detail="Timed out while downloading the URL.")
        try:
            target_url, pin_headers, extensions = pin_public_url(current_url)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        try:
            with httpx.Client(timeout=min(hop_timeout, remaining), follow_redirects=False) as client:
                with client.stream(
                    "GET",
                    target_url,
                    headers={"User-Agent": "PDFChatBot/1.0", **pin_headers},
                    extensions=extensions or None,
                ) as response:
                    if response.status_code in {301, 302, 303, 307, 308}:
                        location = response.headers.get("location")
                        if not location:
                            raise HTTPException(status_code=400, detail="The URL redirected without a destination.")
                        current_url = urljoin(current_url, location)
                        continue
                    if response.status_code != 200:
                        raise HTTPException(
                            status_code=400,
                            detail=f"The URL returned HTTP {response.status_code}.",
                        )
                    content_type = (response.headers.get("content-type") or "").split(";")[0].strip().lower()
                    cd = response.headers.get("content-disposition") or ""
                    match = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", cd, re.I)
                    if match:
                        disposition_name = unquote(match.group(1).strip().strip('"'))
                    parts: list[bytes] = []
                    total = 0
                    for chunk in response.iter_bytes():
                        if time.monotonic() > deadline:
                            raise HTTPException(status_code=408, detail="Timed out while downloading the URL.")
                        total += len(chunk)
                        if total > max_bytes:
                            raise HTTPException(
                                status_code=413,
                                detail=f"The remote file exceeds the {limits['max_file_mb']} MB import limit.",
                            )
                        parts.append(chunk)
                    data = b"".join(parts)
                    final_url = current_url
                    break
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(status_code=400, detail="Could not download the URL. Check the address and try again.")
    else:
        raise HTTPException(status_code=400, detail="Too many redirects while importing the URL.")

    parsed_path = urlparse(final_url).path
    raw_name = disposition_name or unquote(parsed_path.rsplit("/", 1)[-1]) or "download"
    filename = _safe_filename(raw_name)
    ext = extension_of(filename)
    if ext not in SUPPORTED_EXTENSIONS:
        guessed = next((e for e, mime in MIME_BY_EXTENSION.items() if mime == content_type), "")
        if guessed:
            ext = guessed
            filename = f"{filename}{ext}"
        elif data[:5] == b"%PDF-":
            ext = ".pdf"
            filename = f"{filename}.pdf"
        else:
            raise HTTPException(
                status_code=400,
                detail="Unsupported file type. Import PDF, DOCX, PPTX, TXT, MD, CSV, or XLSX files.",
            )
    if not data:
        raise HTTPException(status_code=400, detail="The URL returned an empty file.")
    try:
        validate_magic(ext, data)
        meta = inspect_file(data, filename=filename)
    except PdfError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    page_count = int(meta.get("page_count") or 0)
    requires_password = bool(meta.get("requires_password"))
    if page_count > limits["max_pages"]:
        raise HTTPException(
            status_code=400,
            detail=f"The remote document has {page_count} pages, above the {limits['max_pages']}-page limit.",
        )
    if page_count == 0 and not requires_password:
        raise HTTPException(status_code=400, detail="The remote document has no readable pages.")
    sha = hashlib.sha256(data).hexdigest()
    meta_title = str(meta.get("title") or "").strip() or None

    def _persist_imported() -> dict[str, Any]:
        existing = db.scalar(select(Document).where(Document.user_id == user.id, Document.sha256_hash == sha))
        if existing is not None:
            resp: dict[str, Any] = {"document": _serialize(db, existing), "duplicate": True, "source_url": final_url}
            if existing.requires_password:
                resp["requires_password"] = True
                resp["error_code"] = "PASSWORD_REQUIRED"
            return resp
        db.execute(select(User.id).where(User.id == user.id).with_for_update())
        if storage_used_bytes(db, user.id) + len(data) > limits["storage_quota_bytes"]:
            raise HTTPException(status_code=400, detail="Importing this file would exceed your storage quota.")
        try:
            doc = _store_admin_or_user_document(
                db,
                user,
                filename=filename,
                data=data,
                collection_id=target_collection,
                title=meta_title,
                page_count=page_count,
                requires_password=requires_password,
            )
        except IntegrityError:
            db.rollback()
            existing = db.scalar(select(Document).where(Document.user_id == user.id, Document.sha256_hash == sha))
            if existing is not None:
                resp = {"document": _serialize(db, existing), "duplicate": True, "source_url": final_url}
                if existing.requires_password:
                    resp["requires_password"] = True
                    resp["error_code"] = "PASSWORD_REQUIRED"
                return resp
            raise HTTPException(status_code=500, detail="Could not save the imported document.")
        if requires_password:
            return {
                "document": _serialize(db, doc),
                "duplicate": False,
                "source_url": final_url,
                "requires_password": True,
                "error_code": "PASSWORD_REQUIRED",
            }
        return {"doc_id": doc.id}

    if db.get_bind().dialect.name == "sqlite":
        with _sqlite_upload_lock:
            outcome = _persist_imported()
    else:
        outcome = _persist_imported()
    if "document" in outcome:
        return outcome
    doc_id = outcome["doc_id"]
    ingestion_manager.enqueue(doc_id)
    db.expire_all()
    fresh = db.get(Document, doc_id)
    if fresh is None:
        raise HTTPException(status_code=500, detail="Could not load the imported document.")
    return {"document": _serialize(db, fresh), "duplicate": False, "source_url": final_url}


@router.post("/bulk")
def bulk_documents(
    payload: DocumentBulkRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    enforce_rate_limit(request, "docs:bulk", 60, 3600, suffix=user.id)
    action = payload.action
    if action == "reindex":
        enforce_rate_limit(request, "docs:bulk-reindex", 10, 3600, suffix=user.id)
    ids = list(dict.fromkeys(payload.document_ids))
    docs = list(
        db.scalars(
            select(Document).where(Document.user_id == user.id, Document.id.in_(ids))
        ).all()
    )
    if not docs:
        raise HTTPException(status_code=404, detail="No matching documents found.")
    if action == "move":
        collection_id = (payload.collection_id or "").strip() or None
        if collection_id:
            collection = db.get(Collection, collection_id)
            if collection is None or collection.user_id != user.id:
                raise HTTPException(status_code=404, detail="Collection not found.")
        for doc in docs:
            doc.collection_id = collection_id
            doc.updated_at = utcnow()
        db.commit()
        return {"ok": True, "action": action, "updated": len(docs)}
    if action == "tag":
        extra = _clean_tags(payload.tags or [])
        for doc in docs:
            combined = list(doc.tags or [])
            seen = {t.lower() for t in combined}
            for tag in extra:
                if tag.lower() not in seen:
                    combined.append(tag)
                    seen.add(tag.lower())
            doc.tags = combined[:20]
            doc.updated_at = utcnow()
        db.commit()
        return {"ok": True, "action": action, "updated": len(docs)}
    if action == "reindex":
        storage = get_storage()
        queued = 0
        skipped = 0
        for doc in docs:
            if doc.status in INGEST_PROCESSING or doc.requires_password:
                skipped += 1
                continue
            try:
                exists = storage.exists(doc.storage_key)
            except Exception:
                exists = False
            if not exists:
                skipped += 1
                continue
            prev_status = doc.status
            prev_stage = doc.stage_message
            claimed = db.execute(
                update(Document)
                .where(
                    Document.id == doc.id,
                    Document.user_id == user.id,
                    Document.status.notin_(INGEST_PROCESSING),
                    Document.requires_password.is_(False),
                )
                .values(status="queued", progress_pct=0, stage_message="Queued for indexing", error_message=None)
            )
            if claimed.rowcount != 1:
                db.rollback()
                skipped += 1
                continue
            db.commit()
            try:
                job_id = ingestion_manager.enqueue(doc.id)
            except Exception:
                db.execute(
                    update(Document)
                    .where(Document.id == doc.id, Document.user_id == user.id)
                    .values(status=prev_status, stage_message=prev_stage)
                )
                db.commit()
                skipped += 1
                continue
            if job_id is None:
                db.execute(
                    update(Document)
                    .where(Document.id == doc.id, Document.user_id == user.id)
                    .values(status=prev_status, stage_message=prev_stage)
                )
                db.commit()
                skipped += 1
                continue
            queued += 1
        return {"ok": True, "action": action, "queued": queued, "skipped": skipped}
    # delete
    keys = [doc.storage_key for doc in docs]
    deleted = len(docs)
    _prepare_delete_documents(db, user.id, docs)
    db.execute(
        sa_delete(Document).where(
            Document.user_id == user.id, Document.id.in_([doc.id for doc in docs])
        )
    )
    db.commit()
    storage = get_storage()
    for key in keys:
        try:
            storage.delete(key)
        except Exception:
            pass
    return {"ok": True, "action": action, "deleted": deleted}


@router.post("/bulk-zip")
def bulk_download_zip(
    payload: DocumentZipRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    enforce_rate_limit(request, "docs:bulk-zip", 15, 3600, suffix=user.id)
    ids = list(dict.fromkeys(payload.document_ids))
    docs = list(
        db.scalars(select(Document).where(Document.user_id == user.id, Document.id.in_(ids))).all()
    )
    if not docs:
        raise HTTPException(status_code=404, detail="No matching documents found.")
    estimated_total = sum(max(0, int(d.size_bytes or 0)) for d in docs)
    if estimated_total > MAX_BULK_ZIP_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"Selected documents exceed the {MAX_BULK_ZIP_BYTES // (1024 * 1024)} MB bulk download limit.",
        )
    storage = get_storage()
    archive_file = tempfile.SpooledTemporaryFile(max_size=10 * 1024 * 1024)
    used_names: set[str] = set()
    included = 0
    total_written = 0
    try:
        with zipfile.ZipFile(archive_file, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for doc in docs:
                try:
                    handle = storage.open(doc.storage_key)
                except Exception:
                    continue
                try:
                    raw_name = _safe_filename(doc.original_name or f"{doc.id}.pdf")
                    name = raw_name
                    if name in used_names:
                        stem, dot, ext = name.rpartition(".")
                        name = f"{stem or name}-{doc.id[:8]}{dot}{ext}" if dot else f"{name}-{doc.id[:8]}"
                    used_names.add(name)
                    with archive.open(name, "w") as entry:
                        while True:
                            chunk = handle.read(_UPLOAD_READ_CHUNK_BYTES)
                            if not chunk:
                                break
                            total_written += len(chunk)
                            if total_written > MAX_BULK_ZIP_BYTES:
                                raise HTTPException(
                                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                                    detail=f"Selected documents exceed the {MAX_BULK_ZIP_BYTES // (1024 * 1024)} MB bulk download limit.",
                                )
                            entry.write(chunk)
                    included += 1
                finally:
                    try:
                        handle.close()
                    except Exception:
                        pass
        if included == 0:
            archive_file.close()
            raise HTTPException(status_code=404, detail="The stored files could not be found.")
        archive_file.seek(0)
    except Exception:
        archive_file.close()
        raise

    def iter_archive() -> Iterator[bytes]:
        try:
            while True:
                chunk = archive_file.read(1024 * 1024)
                if not chunk:
                    break
                yield chunk
        finally:
            archive_file.close()

    return StreamingResponse(
        iter_archive(),
        media_type="application/zip",
        headers={
            "Content-Disposition": 'attachment; filename="pdfchat-documents.zip"',
            "Cache-Control": "no-store",
        },
    )


@router.get("")
def list_documents(
    search: str | None = Query(default=None, max_length=200),
    status_filter: str | None = Query(default=None, alias="status"),
    collection_id: str | None = Query(default=None),
    tag: str | None = Query(default=None, max_length=64),
    sort: str = Query(default="newest"),
    limit: int = Query(default=60, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    stmt = select(Document).where(accessible_documents_clause(user.id))
    if search and search.strip():
        needle = like_pattern(search.strip())
        stmt = stmt.where(
            Document.title.ilike(needle, escape="\\") | Document.original_name.ilike(needle, escape="\\")
        )
    if status_filter and status_filter not in {"all", ""}:
        if status_filter == "processing":
            stmt = stmt.where(Document.status.in_(PROCESSING_STATUSES))
        elif status_filter in {"ready", "failed"} | set(PROCESSING_STATUSES):
            stmt = stmt.where(Document.status == status_filter)
    if collection_id and collection_id != "all":
        if collection_id == "none":
            stmt = stmt.where(Document.collection_id.is_(None))
        else:
            stmt = stmt.where(Document.collection_id == collection_id)

    dialect = db.get_bind().dialect.name
    if tag and tag.strip():
        stmt = stmt.where(json_array_contains(Document.tags, tag.strip(), dialect_name=dialect))

    total = int(db.scalar(stmt.with_only_columns(func.count(Document.id)).order_by(None)) or 0)
    if sort == "oldest":
        order_by = (Document.created_at.asc(), Document.id.asc())
    elif sort == "name":
        order_by = (func.lower(Document.title).asc(), Document.id.asc())
    elif sort == "size":
        order_by = (Document.size_bytes.desc(), Document.id.desc())
    elif sort == "pages":
        order_by = (Document.page_count.is_(None).asc(), Document.page_count.desc(), Document.id.desc())
    else:
        order_by = (Document.created_at.desc(), Document.id.desc())

    docs = list(db.scalars(stmt.order_by(*order_by).limit(limit).offset(offset)).all())
    needed_col_ids = {d.collection_id for d in docs if d.collection_id}
    names: dict[str, str] = {}
    if needed_col_ids:
        rows = db.execute(
            select(Collection.id, Collection.name).where(
                Collection.user_id == user.id, Collection.id.in_(needed_col_ids)
            )
        ).all()
        names = {row[0]: row[1] for row in rows}
    api_prefix = get_settings().api_prefix.rstrip("/")
    return {
        "items": [
            document_out(
                d,
                collection_name=names.get(d.collection_id) if d.collection_id else None,
                api_prefix=api_prefix,
            )
            for d in docs
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def _events_snapshot(user_id: str) -> dict[str, tuple[Any, ...]]:
    db = SessionLocal()
    try:
        rows = db.execute(
            select(
                Document.id,
                Document.status,
                Document.progress_pct,
                Document.stage_message,
                Document.error_message,
                Document.page_count,
                Document.chunk_count,
                Document.title,
                Document.collection_id,
                Document.requires_password,
                Document.updated_at,
            ).where(accessible_documents_clause(user_id))
        ).all()
        return {
            row.id: (
                row.status,
                row.progress_pct,
                row.stage_message,
                row.error_message,
                row.page_count,
                row.chunk_count,
                row.title,
                row.collection_id,
                row.requires_password,
                row.updated_at.isoformat() if row.updated_at else None,
            )
            for row in rows
        }
    finally:
        db.close()


def _document_event_payloads(user_id: str, doc_ids: list[str]) -> list[dict[str, Any]]:
    if not doc_ids:
        return []
    db = SessionLocal()
    try:
        docs = list(
            db.scalars(
                select(Document).where(
                    Document.id.in_(doc_ids), accessible_documents_clause(user_id)
                )
            ).all()
        )
        if not docs:
            return []
        needed_col_ids = {
            doc.collection_id for doc in docs if doc.collection_id and doc.user_id == user_id
        }
        names: dict[str, str] = {}
        if needed_col_ids:
            col_rows = db.execute(
                select(Collection.id, Collection.name).where(
                    Collection.user_id == user_id, Collection.id.in_(needed_col_ids)
                )
            ).all()
            names = {row[0]: row[1] for row in col_rows}
        api_prefix = get_settings().api_prefix.rstrip("/")
        by_id = {doc.id: doc for doc in docs}
        payloads: list[dict[str, Any]] = []
        for doc_id in doc_ids:
            doc = by_id.get(doc_id)
            if doc is None:
                continue
            cname = (
                names.get(doc.collection_id)
                if doc.collection_id and doc.user_id == user_id
                else None
            )
            payloads.append(document_out(doc, collection_name=cname, api_prefix=api_prefix))
        return payloads
    finally:
        db.close()


def _document_event_payload(user_id: str, doc_id: str) -> dict[str, Any] | None:
    payloads = _document_event_payloads(user_id, [doc_id])
    return payloads[0] if payloads else None


def _stream_auth_valid(access_token: str | None, api_key_raw: str | None, user_id: str) -> bool:
    now = utcnow()
    db = SessionLocal()
    try:
        user = db.get(User, user_id)
        if user is None or (user.status or "active") != "active":
            return False
        if access_token:
            payload = decode_access_token(access_token)
            if not payload or payload.get("sub") != user_id:
                return False
            session = db.get(UserSession, payload["sid"])
            if (
                session is None
                or session.user_id != user_id
                or session.revoked_at is not None
                or session.expires_at <= now
            ):
                return False
            return True
        if api_key_raw and api_key_raw.startswith("pfc_"):
            parts = api_key_raw.split("_")
            prefix = "_".join(parts[:2]) if len(parts) >= 3 else api_key_raw
            key = db.scalar(select(ApiKey).where(ApiKey.prefix == prefix))
            if (
                key is None
                or key.user_id != user_id
                or key.revoked_at is not None
                or (key.expires_at is not None and key.expires_at <= now)
            ):
                return False
            return hmac.compare_digest(key.key_hash, hash_token(api_key_raw))
        return False
    finally:
        db.close()


@router.get("/events")
async def document_events(request: Request, user: User = Depends(get_current_user)) -> StreamingResponse:
    """Server-Sent Events stream of document status changes for the signed-in user."""
    with _sse_lock:
        current_streams = _sse_active_streams.get(user.id, 0)
        if current_streams >= MAX_SSE_STREAMS_PER_USER:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many active event streams for this account.",
            )
        _sse_active_streams[user.id] = current_streams + 1

    access_token = request.cookies.get(ACCESS_COOKIE)
    auth_header = request.headers.get("authorization", "")
    api_key_raw = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else None

    async def event_stream() -> Any:
        try:
            started = time.monotonic()
            last = await asyncio.to_thread(_events_snapshot, user.id)
            yield sse_line("ready", {"ok": True})
            last_beat = time.monotonic()
            last_auth_check = time.monotonic()
            while time.monotonic() - started < 1800:
                if await request.is_disconnected():
                    break
                has_active = any(state[0] in PROCESSING_STATUSES for state in last.values())
                await asyncio.sleep(1.0 if has_active else 3.0)
                if await request.is_disconnected():
                    break
                now = time.monotonic()
                if now - last_auth_check >= 5.0:
                    still_valid = await asyncio.to_thread(
                        _stream_auth_valid, access_token, api_key_raw, user.id
                    )
                    if not still_valid:
                        yield sse_line("auth_revoked", {"ok": False})
                        break
                    last_auth_check = now
                current = await asyncio.to_thread(_events_snapshot, user.id)
                changed_ids = [doc_id for doc_id, state in current.items() if last.get(doc_id) != state]
                changed = bool(changed_ids)
                if changed_ids:
                    payloads = await asyncio.to_thread(_document_event_payloads, user.id, changed_ids)
                    for payload in payloads:
                        yield sse_line("document", payload)
                for doc_id in [k for k in last if k not in current]:
                    changed = True
                    yield sse_line("document_deleted", {"id": doc_id})
                last = current
                if changed:
                    last_beat = now
                elif now - last_beat >= 12:
                    yield sse_comment("keepalive")
                    last_beat = now
        finally:
            with _sse_lock:
                remaining = _sse_active_streams.get(user.id, 1) - 1
                if remaining <= 0:
                    _sse_active_streams.pop(user.id, None)
                else:
                    _sse_active_streams[user.id] = remaining

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={**SSE_HEADERS, "Connection": "keep-alive"},
    )


@router.get("/{document_id}")
def get_document(
    document_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    doc = _get_doc(db, user.id, document_id, allow_workspace=True)
    names = _collection_names(db, user.id)
    return {"document": _serialize(db, doc, names)}


@router.get("/{document_id}/file")
def download_document(
    document_id: str,
    download: bool = Query(default=False),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> StreamingResponse:
    doc = _get_doc(db, user.id, document_id, allow_workspace=True)
    storage = get_storage()
    try:
        exists = storage.exists(doc.storage_key)
    except Exception:
        exists = False
    if not exists:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="The stored PDF file could not be found. Try re-uploading it.",
        )
    handle = storage.open(doc.storage_key)

    def iter_file() -> Iterator[bytes]:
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

    ext = extension_of(doc.original_name) or ".pdf"
    media_type = MIME_BY_EXTENSION.get(ext, "application/octet-stream")
    ascii_name = re.sub(r"[^A-Za-z0-9._ -]", "_", doc.original_name) or f"document{ext}"
    disposition = "inline" if (not download and ext == ".pdf") else "attachment"
    headers = {
        "Content-Disposition": f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(doc.original_name)}",
        "Cache-Control": "private, max-age=300",
        "X-Content-Type-Options": "nosniff",
    }
    return StreamingResponse(iter_file(), media_type=media_type, headers=headers)


@router.patch("/{document_id}")
def update_document(
    document_id: str,
    payload: DocumentUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    doc = _get_doc(db, user.id, document_id)
    fields = payload.model_fields_set
    if "title" in fields and payload.title is not None:
        title = " ".join(payload.title.split())
        if not title:
            raise HTTPException(status_code=422, detail="Title cannot be empty.")
        doc.title = title[:300]
    if "collection_id" in fields:
        new_collection = (payload.collection_id or "").strip() or None
        if new_collection:
            collection = db.get(Collection, new_collection)
            if collection is None or collection.user_id != user.id:
                raise HTTPException(status_code=404, detail="Collection not found.")
        doc.collection_id = new_collection
    if "tags" in fields and payload.tags is not None:
        doc.tags = _clean_tags(payload.tags)
    doc.updated_at = utcnow()
    db.commit()
    db.refresh(doc)
    from app.services.events import publish_event
    from app.services.retrieval import invalidate_retrieval_cache_for_workspace

    if doc.workspace_id:
        invalidate_retrieval_cache_for_workspace(db, [doc.workspace_id], extra_user_ids={user.id})
    else:
        from app.services.retrieval import invalidate_retrieval_cache

        invalidate_retrieval_cache(user.id)
    publish_event(user.id, "document.updated", {"action": "updated", "document_id": doc.id, "title": doc.title})
    return {"document": _serialize(db, doc)}


@router.post("/{document_id}/unlock")
def unlock_document(
    document_id: str,
    payload: UnlockDocumentRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    enforce_rate_limit(request, "docs:unlock", 30, 900, suffix=user.id)
    doc = _get_doc(db, user.id, document_id)
    if doc.status in PROCESSING_STATUSES:
        raise HTTPException(status_code=409, detail="This PDF is already being indexed.")
    if not doc.requires_password:
        raise HTTPException(status_code=400, detail="This PDF isn't locked and doesn't need a password.")
    prev_status = doc.status
    prev_stage = doc.stage_message
    claimed = db.execute(
        update(Document)
        .where(
            Document.id == doc.id,
            Document.user_id == user.id,
            Document.status.notin_(PROCESSING_STATUSES),
            Document.requires_password.is_(True),
        )
        .values(status="queued", progress_pct=0, stage_message="Queued for unlocking", error_message=None)
    )
    if claimed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="This PDF is already being unlocked or indexed.")
    db.commit()
    try:
        # Wait for the attempt so a wrong password is reported immediately (not via polling).
        job_id = ingestion_manager.enqueue(doc.id, password=payload.password, wait=True)
    except Exception:
        db.execute(
            update(Document)
            .where(Document.id == doc.id, Document.user_id == user.id)
            .values(status=prev_status, stage_message=prev_stage, requires_password=True)
        )
        db.commit()
        raise
    if job_id is None:
        db.execute(
            update(Document)
            .where(Document.id == doc.id, Document.user_id == user.id)
            .values(status=prev_status, stage_message=prev_stage, requires_password=True)
        )
        db.commit()
        raise HTTPException(status_code=404, detail="Document not found.")
    db.expire_all()
    fresh = db.get(Document, doc.id)
    if fresh is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    if fresh.requires_password and fresh.status == "failed":
        message = fresh.error_message or "That password didn't unlock the PDF. Please try again."
        if "password" in message.lower():
            raise HTTPException(status_code=400, detail="That password didn't unlock the PDF. Please try again.")
    elif not fresh.requires_password and fresh.status != "failed" and fresh.parent_document_id and not fresh.is_latest:
        root_id = fresh.parent_document_id
        db.execute(
            update(Document)
            .where(
                Document.user_id == user.id,
                Document.id != fresh.id,
                or_(Document.id == root_id, Document.parent_document_id == root_id),
            )
            .values(is_latest=False)
        )
        fresh.is_latest = True
        db.commit()
        db.refresh(fresh)
    return {"document": _serialize(db, fresh)}


@router.post("/{document_id}/reindex")
def reindex_document(
    document_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    enforce_rate_limit(request, "docs:reindex", 60, 3600, suffix=user.id)
    doc = _get_doc(db, user.id, document_id)
    if doc.status in PROCESSING_STATUSES:
        raise HTTPException(status_code=409, detail="This PDF is already being indexed.")
    if doc.requires_password:
        raise HTTPException(status_code=409, detail="Unlock this PDF with its password before re-indexing.")
    try:
        exists = get_storage().exists(doc.storage_key)
    except Exception:
        exists = False
    if not exists:
        raise HTTPException(status_code=409, detail="The stored PDF file is missing. Upload the PDF again.")
    prev_status = doc.status
    prev_stage = doc.stage_message
    claimed = db.execute(
        update(Document)
        .where(
            Document.id == doc.id,
            Document.user_id == user.id,
            Document.status.notin_(PROCESSING_STATUSES),
            Document.requires_password.is_(False),
        )
        .values(status="queued", progress_pct=0, stage_message="Queued for indexing", error_message=None)
    )
    if claimed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="This PDF is already being indexed.")
    db.commit()
    try:
        job_id = ingestion_manager.enqueue(doc.id)
    except Exception:
        db.execute(
            update(Document)
            .where(Document.id == doc.id, Document.user_id == user.id)
            .values(status=prev_status, stage_message=prev_stage)
        )
        db.commit()
        raise
    if job_id is None:
        db.execute(
            update(Document)
            .where(Document.id == doc.id, Document.user_id == user.id)
            .values(status=prev_status, stage_message=prev_stage)
        )
        db.commit()
        raise HTTPException(status_code=404, detail="Document not found.")
    db.expire_all()
    fresh = db.get(Document, doc.id) or doc
    return {"document": _serialize(db, fresh)}


@router.delete("/{document_id}")
def delete_document(
    document_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    doc = _get_doc(db, user.id, document_id)
    storage_key = doc.storage_key
    _prepare_delete_documents(db, user.id, [doc])
    db.delete(doc)
    db.commit()
    try:
        get_storage().delete(storage_key)
    except Exception:
        pass
    return {"ok": True}
