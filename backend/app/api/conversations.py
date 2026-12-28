from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, load_only, selectinload

from app.api.deps import enforce_rate_limit, get_current_user
from app.core.config import get_settings
from app.core.db import SessionLocal, get_db
from app.core.sql_utils import like_pattern
from app.core.sse import SSE_HEADERS, sse_line
from app.models import (
    Collection,
    Conversation,
    ConversationDocument,
    Document,
    Message,
    SavedNote,
    User,
    utcnow,
)
from app.schemas import (
    ConversationCreate,
    ConversationUpdate,
    ExportRequest,
    FeedbackRequest,
    MessageCreate,
)
from app.serializers import (
    collection_out,
    conversation_out,
    document_out,
    message_out,
)
from app.services.access import accessible_documents_clause
from app.services.export import export_conversation
from app.services.rag import get_scope_documents, stream_rag_response
from app.services.text import truncate

logger = logging.getLogger(__name__)

router = APIRouter(tags=["conversations"])


# ------------------------------------------------------------------ helpers


def _get_conversation(db: Session, user_id: str, conversation_id: str) -> Conversation:
    conv = db.get(Conversation, conversation_id)
    if conv is None or conv.user_id != user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
    return conv


def _collection_map(db: Session, user_id: str) -> dict[str, Collection]:
    rows = db.scalars(select(Collection).where(Collection.user_id == user_id)).all()
    return {c.id: c for c in rows}


def _doc_preview(doc: Document) -> dict[str, Any]:
    return {
        "id": doc.id,
        "title": doc.title,
        "original_name": doc.original_name,
        "status": doc.status,
        "page_count": doc.page_count,
        "collection_id": doc.collection_id,
    }


def _validate_document_ids(db: Session, user_id: str, document_ids: list[str]) -> list[str]:
    """Validate that every document belongs to the user; return unique ids in input order."""
    unique = list(dict.fromkeys(document_ids))
    if not unique:
        return []
    owned = set(
        db.scalars(
            select(Document.id).where(accessible_documents_clause(user_id), Document.id.in_(unique))
        ).all()
    )
    missing = [doc_id for doc_id in unique if doc_id not in owned]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="One or more selected PDFs are unavailable. Refresh the page and try again.",
        )
    return unique


def _conversation_detail(db: Session, user: User, conv: Conversation) -> dict[str, Any]:
    api_prefix = get_settings().api_prefix.rstrip("/")
    scope_docs = get_scope_documents(db, user.id, conv)
    needed_col_ids = {d.collection_id for d in scope_docs if d.collection_id}
    if conv.collection_id:
        needed_col_ids.add(conv.collection_id)
    names: dict[str, Collection] = {}
    if needed_col_ids:
        rows = db.scalars(
            select(Collection).where(Collection.user_id == user.id, Collection.id.in_(needed_col_ids))
        ).all()
        names = {c.id: c for c in rows}
    linked_ids = list(
        db.scalars(
            select(ConversationDocument.document_id)
            .where(ConversationDocument.conversation_id == conv.id)
            .order_by(ConversationDocument.added_at)
        ).all()
    )
    msgs = list(
        db.scalars(
            select(Message)
            .options(selectinload(Message.citations))
            .where(Message.conversation_id == conv.id)
            .order_by(Message.created_at.asc(), Message.id.asc())
        ).all()
    )
    cited_doc_ids = {c.document_id for m in msgs for c in m.citations if c.document_id}
    available_doc_ids: set[str] = set()
    if cited_doc_ids:
        available_doc_ids = set(
            db.scalars(
                select(Document.id).where(
                    accessible_documents_clause(user.id), Document.id.in_(cited_doc_ids)
                )
            ).all()
        )
    msg_ids = [m.id for m in msgs]
    saved_map: dict[str, str] = {}
    if msg_ids:
        rows = db.execute(
            select(SavedNote.message_id, SavedNote.id).where(
                SavedNote.user_id == user.id, SavedNote.message_id.in_(msg_ids)
            )
        ).all()
        saved_map = {row[0]: row[1] for row in rows if row[0]}
    collection = names.get(conv.collection_id) if conv.collection_id else None
    summary = conversation_out(
        conv,
        message_count=len(msgs),
        doc_count=len(scope_docs),
        collection_name=collection.name if collection else None,
        last_message=truncate(msgs[-1].content, 160) if msgs else None,
    )
    return {
        "conversation": summary,
        "collection": collection_out(collection) if collection else None,
        "documents": [
            document_out(
                d,
                collection_name=names[d.collection_id].name if d.collection_id in names else None,
                api_prefix=api_prefix,
            )
            for d in scope_docs
        ],
        "linked_document_ids": linked_ids,
        "messages": [
            message_out(m, available_doc_ids=available_doc_ids, saved_note_id=saved_map.get(m.id))
            for m in msgs
        ],
    }


def _conversation_cards(
    db: Session,
    user_id: str,
    convs: list[Conversation],
    *,
    collection_map: dict[str, Collection] | None = None,
) -> list[dict[str, Any]]:
    if not convs:
        return []
    needed_col_ids = {c.collection_id for c in convs if c.collection_id}
    if collection_map is not None:
        names = collection_map
    elif needed_col_ids:
        col_rows = db.scalars(
            select(Collection).where(Collection.user_id == user_id, Collection.id.in_(needed_col_ids))
        ).all()
        names = {c.id: c for c in col_rows}
    else:
        names = {}

    ids = [c.id for c in convs]
    selected_conv_ids = [c.id for c in convs if c.scope_mode not in {"all", "collection"}]
    linked: dict[str, list[str]] = defaultdict(list)
    all_linked_doc_ids: set[str] = set()
    if selected_conv_ids:
        linked_rows = db.execute(
            select(ConversationDocument.conversation_id, ConversationDocument.document_id)
            .where(ConversationDocument.conversation_id.in_(selected_conv_ids))
            .order_by(ConversationDocument.added_at)
        ).all()
        for conv_id, doc_id in linked_rows:
            linked[conv_id].append(doc_id)
            all_linked_doc_ids.add(doc_id)

    has_all_scope = any(c.scope_mode == "all" for c in convs)
    collection_scope_ids = {c.collection_id for c in convs if c.scope_mode == "collection" and c.collection_id}
    ready_docs: list[Document] = []
    if has_all_scope or collection_scope_ids or all_linked_doc_ids:
        doc_stmt = (
            select(Document)
            .options(
                load_only(
                    Document.id,
                    Document.title,
                    Document.original_name,
                    Document.status,
                    Document.page_count,
                    Document.collection_id,
                    Document.created_at,
                )
            )
            .where(accessible_documents_clause(user_id), Document.status == "ready")
        )
        if not has_all_scope:
            scope_preds = []
            if all_linked_doc_ids:
                scope_preds.append(Document.id.in_(all_linked_doc_ids))
            if collection_scope_ids:
                scope_preds.append(Document.collection_id.in_(collection_scope_ids))
            doc_stmt = doc_stmt.where(or_(*scope_preds))
        ready_docs = list(db.scalars(doc_stmt.order_by(Document.created_at.asc())).all())

    ready_by_id = {d.id: d for d in ready_docs}
    ready_by_collection: dict[str, list[Document]] = defaultdict(list)
    for d in ready_docs:
        if d.collection_id:
            ready_by_collection[d.collection_id].append(d)

    counts_rows = db.execute(
        select(Message.conversation_id, func.count(Message.id))
        .where(Message.conversation_id.in_(ids))
        .group_by(Message.conversation_id)
    ).all()
    counts = {row[0]: int(row[1]) for row in counts_rows}

    rn = func.row_number().over(
        partition_by=Message.conversation_id, order_by=(Message.created_at.desc(), Message.id.desc())
    ).label("rn")
    subq = (
        select(Message.conversation_id.label("cid"), Message.content.label("content"), rn)
        .where(Message.conversation_id.in_(ids))
        .subquery()
    )
    last_rows = db.execute(select(subq.c.cid, subq.c.content).where(subq.c.rn == 1)).all()
    last_message = {row[0]: row[1] for row in last_rows}

    cards: list[dict[str, Any]] = []
    for conv in convs:
        if conv.scope_mode == "all":
            scope_docs = ready_docs
        elif conv.scope_mode == "collection":
            scope_docs = ready_by_collection.get(conv.collection_id or "", [])
        else:
            scope_docs = [ready_by_id[doc_id] for doc_id in linked.get(conv.id, []) if doc_id in ready_by_id]
        collection = names.get(conv.collection_id) if conv.collection_id else None
        preview = last_message.get(conv.id)
        cards.append(
            conversation_out(
                conv,
                message_count=counts.get(conv.id, 0),
                doc_count=len(scope_docs),
                collection_name=collection.name if collection else None,
                last_message=truncate(preview, 160) if preview else None,
                documents=[_doc_preview(d) for d in scope_docs[:4]],
            )
        )
    return cards


# ------------------------------------------------------------------ CRUD


@router.get("/conversations")
def list_conversations(
    search: str | None = Query(default=None, max_length=200),
    collection_id: str | None = Query(default=None),
    document_id: str | None = Query(default=None),
    filter: str = Query(default="active", pattern="^(active|archived|all)$"),
    pinned: bool | None = Query(default=None),
    sort: str = Query(default="recent", pattern="^(recent|oldest|title)$"),
    limit: int = Query(default=60, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    stmt = select(Conversation).where(Conversation.user_id == user.id)
    if filter == "active":
        stmt = stmt.where(Conversation.is_archived.is_(False))
    elif filter == "archived":
        stmt = stmt.where(Conversation.is_archived.is_(True))
    if pinned is not None:
        stmt = stmt.where(Conversation.is_pinned.is_(pinned))

    if search and search.strip():
        like = like_pattern(search.strip())
        msg_match = select(Message.conversation_id).where(
            Message.user_id == user.id, Message.content.ilike(like, escape="\\")
        )
        doc_match = (
            select(ConversationDocument.conversation_id)
            .join(Document, Document.id == ConversationDocument.document_id)
            .where(
                accessible_documents_clause(user.id),
                or_(
                    Document.title.ilike(like, escape="\\"),
                    Document.original_name.ilike(like, escape="\\"),
                ),
            )
        )
        stmt = stmt.where(
            or_(
                Conversation.title.ilike(like, escape="\\"),
                Conversation.id.in_(msg_match),
                Conversation.id.in_(doc_match),
            )
        )

    if collection_id == "none":
        stmt = stmt.where(Conversation.collection_id.is_(None))
    elif collection_id and collection_id != "all":
        linked_in_collection = (
            select(ConversationDocument.conversation_id)
            .join(Document, Document.id == ConversationDocument.document_id)
            .where(accessible_documents_clause(user.id), Document.collection_id == collection_id)
        )
        stmt = stmt.where(
            or_(Conversation.collection_id == collection_id, Conversation.id.in_(linked_in_collection))
        )

    if document_id and document_id != "all":
        doc = db.scalar(
            select(Document).where(Document.id == document_id, accessible_documents_clause(user.id))
        )
        if doc is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found.")
        linked_to_doc = select(ConversationDocument.conversation_id).where(
            ConversationDocument.document_id == doc.id
        )
        scope_conditions = [Conversation.id.in_(linked_to_doc), Conversation.scope_mode == "all"]
        if doc.collection_id:
            scope_conditions.append(
                (Conversation.scope_mode == "collection") & (Conversation.collection_id == doc.collection_id)
            )
        stmt = stmt.where(or_(*scope_conditions))

    total = int(db.scalar(stmt.with_only_columns(func.count(Conversation.id)).order_by(None)) or 0)
    if sort == "oldest":
        order_by = (Conversation.last_msg_at.asc(), Conversation.id.asc())
    elif sort == "title":
        order_by = (func.lower(Conversation.title).asc(), Conversation.id.asc())
    else:
        order_by = (Conversation.is_pinned.desc(), Conversation.last_msg_at.desc(), Conversation.id.desc())
    page = list(db.scalars(stmt.order_by(*order_by).limit(limit).offset(offset)).all())
    return {"items": _conversation_cards(db, user.id, page), "total": total, "limit": limit, "offset": offset}


@router.post("/conversations", status_code=status.HTTP_201_CREATED)
def create_conversation(
    payload: ConversationCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    mode = payload.scope_mode
    collection_id = (payload.collection_id or "").strip() or None
    if mode == "collection":
        collection = db.get(Collection, collection_id) if collection_id else None
        if collection is None or collection.user_id != user.id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Choose one of your collections for this chat.",
            )
    elif collection_id:
        collection = db.get(Collection, collection_id)
        if collection is None or collection.user_id != user.id:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Collection not found.")
    doc_ids = _validate_document_ids(db, user.id, payload.document_ids if mode == "selected" else [])
    title = " ".join((payload.title or "").split()) or "New Chat"
    conv = Conversation(
        user_id=user.id,
        title=title[:240],
        scope_mode=mode,
        collection_id=collection_id if mode == "collection" else (collection_id if collection_id else None),
    )
    db.add(conv)
    db.flush()
    for doc_id in doc_ids:
        db.add(ConversationDocument(conversation_id=conv.id, document_id=doc_id))
    db.commit()
    db.refresh(conv)
    return _conversation_detail(db, user, conv)


@router.get("/conversations/{conversation_id}")
def get_conversation(
    conversation_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    conv = _get_conversation(db, user.id, conversation_id)
    return _conversation_detail(db, user, conv)


@router.patch("/conversations/{conversation_id}")
def update_conversation(
    conversation_id: str,
    payload: ConversationUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    conv = _get_conversation(db, user.id, conversation_id)
    fields = payload.model_fields_set
    if "title" in fields and payload.title is not None:
        title = " ".join(payload.title.split())
        if not title:
            raise HTTPException(status_code=422, detail="Title cannot be empty.")
        conv.title = title[:240]
    if "is_pinned" in fields and payload.is_pinned is not None:
        conv.is_pinned = payload.is_pinned
    if "is_archived" in fields and payload.is_archived is not None:
        conv.is_archived = payload.is_archived

    new_mode = payload.scope_mode if payload.scope_mode is not None else conv.scope_mode
    if "document_ids" in fields and payload.document_ids is not None:
        doc_ids = _validate_document_ids(db, user.id, payload.document_ids)
        db.execute(
            ConversationDocument.__table__.delete().where(
                ConversationDocument.conversation_id == conv.id
            )
        )
        for doc_id in doc_ids:
            db.add(ConversationDocument(conversation_id=conv.id, document_id=doc_id))
        # Changing the active document set always means an explicit "selected PDFs" scope.
        if "scope_mode" not in fields or payload.scope_mode is None:
            new_mode = "selected"

    if "collection_id" in fields or payload.scope_mode == "collection":
        # Switching to collection scope always requires naming the collection explicitly.
        explicit_collection = payload.scope_mode == "collection" or "collection_id" in fields
        candidate = payload.collection_id if explicit_collection else conv.collection_id
        candidate = (candidate or "").strip() or None
        if new_mode == "collection":
            collection = db.get(Collection, candidate) if candidate else None
            if collection is None or collection.user_id != user.id:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Choose one of your collections for this chat.",
                )
            conv.collection_id = candidate
        else:
            if candidate:
                collection = db.get(Collection, candidate)
                if collection is None or collection.user_id != user.id:
                    raise HTTPException(status_code=422, detail="Collection not found.")
            conv.collection_id = candidate
    conv.scope_mode = new_mode
    conv.updated_at = utcnow()
    db.commit()
    db.refresh(conv)
    return _conversation_detail(db, user, conv)


@router.delete("/conversations/{conversation_id}")
def delete_conversation(
    conversation_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    conv = _get_conversation(db, user.id, conversation_id)
    db.delete(conv)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ streaming


def _stream_response(
    *,
    conversation_id: str,
    user_id: str,
    request: Request,
    content: str | None = None,
    regenerate: bool = False,
) -> StreamingResponse:
    enforce_rate_limit(request, "chat:stream", 120, 300, suffix=user_id)
    from app.services.limits import enforce_daily_limit

    db = SessionLocal()
    try:
        conv = db.get(Conversation, conversation_id)
        if conv is None or conv.user_id != user_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found.")
        chat_user = db.get(User, user_id)
        if chat_user is not None:
            enforce_daily_limit(db, chat_user, "chat")
    finally:
        db.close()

    def event_stream() -> Iterator[str]:
        try:
            for event, data in stream_rag_response(
                conversation_id=conversation_id,
                user_id=user_id,
                content=content,
                regenerate=regenerate,
            ):
                yield sse_line(event, data)
        except GeneratorExit:
            raise
        except Exception:
            logger.exception("Chat SSE stream failed")
            yield sse_line(
                "error",
                {"code": "INTERNAL_ERROR", "message": "Something went wrong while answering. Please try again."},
            )

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={**SSE_HEADERS, "Connection": "keep-alive"},
    )


@router.post("/conversations/{conversation_id}/messages")
def send_message(
    conversation_id: str,
    payload: MessageCreate,
    request: Request,
    user: User = Depends(get_current_user),
) -> StreamingResponse:
    """Run the RAG pipeline and stream the grounded answer as Server-Sent Events."""
    return _stream_response(
        conversation_id=conversation_id, user_id=user.id, request=request, content=payload.content
    )


@router.post("/conversations/{conversation_id}/regenerate")
def regenerate_message(
    conversation_id: str,
    request: Request,
    user: User = Depends(get_current_user),
) -> StreamingResponse:
    return _stream_response(conversation_id=conversation_id, user_id=user.id, request=request, regenerate=True)


# ------------------------------------------------------------------ export / feedback


def _export_response(
    db: Session, user: User, conversation_id: str, fmt: str
) -> Response:
    conv = _get_conversation(db, user.id, conversation_id)
    msgs = list(
        db.scalars(
            select(Message)
            .options(selectinload(Message.citations))
            .where(Message.conversation_id == conv.id)
            .order_by(Message.created_at.asc(), Message.id.asc())
        ).all()
    )
    collection = db.get(Collection, conv.collection_id) if conv.collection_id else None
    if collection is not None and collection.user_id != user.id:
        collection = None
    docs = get_scope_documents(db, user.id, conv)
    payload, media_type, filename = export_conversation(
        conv,
        msgs,
        fmt,
        collection_name=collection.name if collection else None,
        doc_titles=[d.title for d in docs[:6]],
    )
    return Response(
        content=payload,
        media_type=media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/conversations/{conversation_id}/export")
def export_chat(
    conversation_id: str,
    payload: ExportRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    return _export_response(db, user, conversation_id, payload.format)


@router.get("/conversations/{conversation_id}/export")
def export_chat_get(
    conversation_id: str,
    format: str = Query(default="md", pattern="^(md|txt|pdf)$"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    return _export_response(db, user, conversation_id, format)


@router.patch("/messages/{message_id}/feedback")
def rate_message(
    message_id: str,
    payload: FeedbackRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    message = db.get(Message, message_id)
    if message is None or message.user_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found.")
    if message.role != "assistant":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Only assistant messages can be rated.",
        )
    message.feedback = payload.feedback
    db.commit()
    return {"ok": True, "message_id": message.id, "feedback": message.feedback}
