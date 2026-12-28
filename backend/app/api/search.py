from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import Text, cast, func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import enforce_rate_limit, get_current_user
from app.core.db import get_db
from app.core.sql_utils import like_pattern
from app.models import (
    Conversation,
    Document,
    DocumentChunk,
    Message,
    QuizAttempt,
    SavedNote,
    User,
)
from app.serializers import iso
from app.services.access import accessible_documents_clause

router = APIRouter(prefix="/search", tags=["search"])


def _snippet(text: str, query: str, radius: int = 140) -> str:
    plain = " ".join((text or "").split())
    if not plain:
        return ""
    idx = plain.lower().find(query.lower())
    if idx < 0:
        return plain[: radius * 2] + ("…" if len(plain) > radius * 2 else "")
    start = max(0, idx - radius)
    end = min(len(plain), idx + len(query) + radius)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(plain) else ""
    return f"{prefix}{plain[start:end]}{suffix}"


@router.get("")
def global_search(
    request: Request,
    q: str = Query(min_length=1, max_length=200),
    scope: Literal["all", "docs", "chats", "notes", "quizzes"] = Query(default="all"),
    limit: int = Query(default=10, ge=1, le=50),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    enforce_rate_limit(request, "search:global", 60, 60, suffix=user.id)
    query_text = q.strip()
    if not query_text:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Search query cannot be blank.",
        )
    needle = like_pattern(query_text)
    items: list[dict[str, Any]] = []
    total_count = 0

    if scope in {"all", "docs"}:
        doc_filter = (
            accessible_documents_clause(user.id),
            DocumentChunk.content.ilike(needle, escape="\\"),
        )
        rows = db.execute(
            select(
                DocumentChunk.id,
                DocumentChunk.page_number,
                DocumentChunk.section_title,
                DocumentChunk.content,
                Document.id,
                Document.title,
                Document.updated_at,
            )
            .join(Document, Document.id == DocumentChunk.document_id)
            .where(*doc_filter)
            .order_by(Document.updated_at.desc())
            .limit(limit)
        ).all()
        for chunk_id, page_number, section_title, content, doc_id, doc_title, doc_updated_at in rows:
            items.append(
                {
                    "kind": "doc",
                    "id": chunk_id,
                    "title": doc_title,
                    "subtitle": f"Page {page_number}" + (f" · {section_title}" if section_title else ""),
                    "snippet": _snippet(content, query_text),
                    "document_id": doc_id,
                    "page_number": page_number,
                    "section": section_title,
                    "created_at": iso(doc_updated_at),
                    "jump_url": f"/library?doc={doc_id}&page={page_number}",
                }
            )
        if len(rows) < limit:
            total_count += len(rows)
        else:
            total_count += int(
                db.scalar(
                    select(func.count(DocumentChunk.id))
                    .join(Document, Document.id == DocumentChunk.document_id)
                    .where(*doc_filter)
                )
                or 0
            )

    if scope in {"all", "chats"}:
        chat_filter = (
            Message.user_id == user.id,
            Conversation.user_id == user.id,
            Message.content.ilike(needle, escape="\\"),
        )
        rows = db.execute(
            select(
                Message.id,
                Message.role,
                Message.content,
                Message.created_at,
                Conversation.id,
                Conversation.title,
            )
            .join(Conversation, Conversation.id == Message.conversation_id)
            .where(*chat_filter)
            .order_by(Message.created_at.desc())
            .limit(limit)
        ).all()
        for msg_id, msg_role, msg_content, msg_created_at, conv_id, conv_title in rows:
            items.append(
                {
                    "kind": "chat",
                    "id": msg_id,
                    "title": conv_title,
                    "subtitle": f"{'You' if msg_role == 'user' else 'Assistant'} · {iso(msg_created_at) or ''}",
                    "snippet": _snippet(msg_content, query_text),
                    "conversation_id": conv_id,
                    "message_id": msg_id,
                    "created_at": iso(msg_created_at),
                    "jump_url": f"/chat/{conv_id}",
                }
            )
        if len(rows) < limit:
            total_count += len(rows)
        else:
            total_count += int(
                db.scalar(
                    select(func.count(Message.id))
                    .join(Conversation, Conversation.id == Message.conversation_id)
                    .where(*chat_filter)
                )
                or 0
            )

    if scope in {"all", "notes"}:
        note_filter = (
            SavedNote.user_id == user.id,
            or_(
                SavedNote.title.ilike(needle, escape="\\"),
                SavedNote.content.ilike(needle, escape="\\"),
            ),
        )
        rows = db.execute(
            select(
                SavedNote.id,
                SavedNote.title,
                SavedNote.folder,
                SavedNote.content,
                SavedNote.updated_at,
            )
            .where(*note_filter)
            .order_by(SavedNote.updated_at.desc())
            .limit(limit)
        ).all()
        for note_id, note_title, note_folder, note_content, note_updated_at in rows:
            items.append(
                {
                    "kind": "note",
                    "id": note_id,
                    "title": note_title or "Saved answer",
                    "subtitle": f"Saved note{' · ' + note_folder if note_folder else ''}",
                    "snippet": _snippet(note_content, query_text),
                    "note_id": note_id,
                    "created_at": iso(note_updated_at),
                    "jump_url": f"/saved?note={note_id}",
                }
            )
        if len(rows) < limit:
            total_count += len(rows)
        else:
            total_count += int(
                db.scalar(select(func.count(SavedNote.id)).where(*note_filter)) or 0
            )

    if scope in {"all", "quizzes"}:
        quiz_filter = (
            QuizAttempt.user_id == user.id,
            or_(
                QuizAttempt.title.ilike(needle, escape="\\"),
                cast(QuizAttempt.questions, Text).ilike(needle, escape="\\"),
            ),
        )
        rows = db.scalars(
            select(QuizAttempt)
            .where(*quiz_filter)
            .order_by(QuizAttempt.started_at.desc())
            .limit(limit)
        ).all()
        for attempt in rows:
            matched_question = ""
            for question in attempt.questions or []:
                text = str(question.get("question") or "")
                if query_text.lower() in text.lower():
                    matched_question = text
                    break
            items.append(
                {
                    "kind": "quiz",
                    "id": attempt.id,
                    "title": attempt.title,
                    "subtitle": f"Quiz · {attempt.status} · {int(attempt.score or 0)}/{int(attempt.total or len(attempt.questions or []))}",
                    "snippet": _snippet(matched_question or attempt.title, query_text),
                    "quiz_id": attempt.id,
                    "created_at": iso(attempt.started_at),
                    "jump_url": f"/quiz?quizId={attempt.id}",
                }
            )
        if len(rows) < limit:
            total_count += len(rows)
        else:
            total_count += int(
                db.scalar(select(func.count(QuizAttempt.id)).where(*quiz_filter)) or 0
            )
    if scope == "all":
        groups: dict[str, list[dict[str, Any]]] = {}
        for item in items:
            groups.setdefault(item["kind"], []).append(item)
        kinds = ("doc", "chat", "note", "quiz")
        balanced: list[dict[str, Any]] = []
        index = 0
        while len(balanced) < limit and any(index < len(groups.get(kind, [])) for kind in kinds):
            for kind in kinds:
                group = groups.get(kind, [])
                if index < len(group):
                    balanced.append(group[index])
                    if len(balanced) >= limit:
                        break
            index += 1
        return {
            "query": query_text,
            "scope": scope,
            "items": balanced,
            "total": total_count,
        }
    return {"query": query_text, "scope": scope, "items": items[:limit], "total": total_count}
