from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.api.conversations import _conversation_cards
from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.db import get_db
from app.models import Collection, Conversation, Document, SavedNote, User
from app.serializers import PROCESSING_STATUSES, collection_out, document_out
from app.services.limits import resolve_user_limits

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("/summary")
def dashboard_summary(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict[str, Any]:
    api_prefix = get_settings().api_prefix.rstrip("/")
    ready_expr = Document.status == "ready"
    ocr_ready_expr = and_(ready_expr, or_(Document.is_scanned.is_(True), Document.ocr_pages > 0))

    collection_rows = db.execute(
        select(
            Collection,
            func.count(Document.id),
            func.coalesce(func.sum(case((ready_expr, 1), else_=0)), 0),
            func.coalesce(func.sum(case((ready_expr, Document.page_count), else_=0)), 0),
        )
        .outerjoin(Document, Document.collection_id == Collection.id)
        .where(Collection.user_id == user.id)
        .group_by(Collection.id)
        .order_by(Collection.created_at.asc())
    ).all()
    collection_map = {c.id: c for c, *_ in collection_rows}
    names = {cid: c.name for cid, c in collection_map.items()}

    recent_docs = list(
        db.scalars(
            select(Document)
            .where(Document.user_id == user.id)
            .order_by(Document.created_at.desc())
            .limit(6)
        ).all()
    )
    processing_docs = list(
        db.scalars(
            select(Document)
            .where(Document.user_id == user.id, Document.status.in_(PROCESSING_STATUSES))
            .order_by(Document.created_at.desc())
        ).all()
    )
    agg = db.execute(
        select(
            func.count(Document.id),
            func.coalesce(func.sum(case((ready_expr, 1), else_=0)), 0),
            func.coalesce(func.sum(case((Document.status == "failed", 1), else_=0)), 0),
            func.coalesce(func.sum(case((ready_expr, Document.page_count), else_=0)), 0),
            func.coalesce(func.sum(case((ready_expr, Document.chunk_count), else_=0)), 0),
            func.coalesce(func.sum(Document.size_bytes), 0),
            func.coalesce(func.sum(case((ocr_ready_expr, 1), else_=0)), 0),
        ).where(Document.user_id == user.id)
    ).one()
    docs_total = int(agg[0] or 0)
    ready_count = int(agg[1] or 0)
    failed_count = int(agg[2] or 0)
    pages_indexed = int(agg[3] or 0)
    chunks_total = int(agg[4] or 0)
    storage_used = int(agg[5] or 0)
    ocr_documents = int(agg[6] or 0)

    counts_row = db.execute(
        select(
            select(func.count(Conversation.id))
            .where(Conversation.user_id == user.id, Conversation.is_archived.is_(False))
            .scalar_subquery(),
            select(func.count(SavedNote.id))
            .where(SavedNote.user_id == user.id)
            .scalar_subquery(),
        )
    ).one()
    conv_total = int(counts_row[0] or 0)
    saved_total = int(counts_row[1] or 0)

    recent_convs = list(
        db.scalars(
            select(Conversation)
            .where(Conversation.user_id == user.id, Conversation.is_archived.is_(False))
            .order_by(Conversation.last_msg_at.desc())
            .limit(5)
        ).all()
    )
    storage_quota = resolve_user_limits(db, user)["storage_quota_bytes"]

    return {
        "kpis": {
            "documents_total": docs_total,
            "documents_ready": ready_count,
            "documents_processing": len(processing_docs),
            "documents_failed": failed_count,
            "pages_indexed": pages_indexed,
            "chunks_total": chunks_total,
            "conversations_total": conv_total,
            "saved_total": saved_total,
            "storage_used_bytes": storage_used,
            "storage_quota_bytes": storage_quota,
            "ocr_documents": ocr_documents,
        },
        "recent_documents": [
            document_out(
                d,
                collection_name=names.get(d.collection_id) if d.collection_id else None,
                api_prefix=api_prefix,
            )
            for d in recent_docs
        ],
        "processing_documents": [
            document_out(
                d,
                collection_name=names.get(d.collection_id) if d.collection_id else None,
                api_prefix=api_prefix,
            )
            for d in processing_docs
        ],
        "recent_conversations": _conversation_cards(
            db, user.id, recent_convs, collection_map=collection_map
        ),
        "collections": [
            collection_out(c, document_count=doc_count, ready_count=ready_count, page_count=pages)
            for c, doc_count, ready_count, pages in collection_rows
        ],
        "onboarding": {
            "has_documents": docs_total > 0,
            "has_ready_documents": ready_count > 0,
            "has_collections": len(collection_rows) > 0,
            "has_conversations": conv_total > 0,
        },
    }
