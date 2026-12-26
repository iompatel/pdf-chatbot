from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from app.api.deps import (
    enforce_last_super_admin,
    enforce_rate_limit,
    get_current_user,
)
from app.core.db import get_db
from app.core.security import clear_auth_cookies, hash_password, verify_password
from app.core.storage import get_storage
from app.models import (
    ApiKey,
    Collection,
    Conversation,
    ConversationDocument,
    Document,
    Flashcard,
    FlashcardDeck,
    Message,
    MessageCitation,
    QuizAttempt,
    SavedNote,
    User,
    UserSession,
    utcnow,
)
from app.schemas import ChangePasswordRequest, DeleteAccountRequest, Preferences, UserUpdateRequest
from app.serializers import (
    collection_out,
    conversation_out,
    document_out,
    iso,
    merged_preferences,
    message_out,
    saved_out,
    session_out,
    storage_used_bytes,
    user_out,
)
from app.services.rag import get_scope_documents

router = APIRouter(prefix="/me", tags=["me"])


def _load_user(db: Session, user_id: str) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account no longer exists.")
    return user


def _impersonation_info(request: Request, db: Session) -> dict[str, Any] | None:
    impersonator_id = getattr(request.state, "impersonator_id", None)
    if not impersonator_id:
        return None
    impersonator = db.get(User, impersonator_id)
    return {
        "impersonator_id": impersonator_id,
        "impersonator_email": impersonator.email if impersonator else None,
        "impersonator_name": impersonator.full_name if impersonator else None,
    }


@router.get("")
def get_me(request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    db_user = _load_user(db, user.id)
    return {
        "user": user_out(db_user, used_bytes=storage_used_bytes(db, db_user.id)),
        "impersonating": _impersonation_info(request, db),
    }


@router.patch("")
def update_me(
    payload: UserUpdateRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    db_user = _load_user(db, user.id)
    fields = payload.model_fields_set
    if "full_name" in fields and payload.full_name is not None:
        db_user.full_name = payload.full_name
    if "avatar_url" in fields:
        avatar = (payload.avatar_url or "").strip()
        if avatar and not (avatar.startswith("https://") or avatar.startswith("http://")):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Avatar URL must start with http:// or https://.",
            )
        db_user.avatar_url = avatar or None
    if payload.preferences is not None:
        merged = merged_preferences(db_user)
        merged.update({k: v for k, v in payload.preferences.items() if k in merged})
        try:
            validated_prefs = Preferences(**merged)
        except ValidationError as exc:
            first = exc.errors()[0] if exc.errors() else {}
            field = ".".join(str(p) for p in first.get("loc", []))
            message = str(first.get("msg", "Invalid value.")).replace("Value error, ", "")
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"{field}: {message}" if field else message,
            )
        stored_extra = {
            key: value
            for key, value in (db_user.preferences or {}).items()
            if key == "oauth_provider"
        }
        saved_prefs = validated_prefs.model_dump()
        saved_prefs.update(stored_extra)
        db_user.preferences = saved_prefs
    db_user.updated_at = utcnow()
    db.commit()
    db.refresh(db_user)
    return {"user": user_out(db_user, used_bytes=storage_used_bytes(db, db_user.id))}


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    enforce_rate_limit(request, "me:password", 10, 900, suffix=user.id)
    if getattr(request.state, "impersonator_id", None):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can't change the password while impersonating another account.",
        )
    db_user = _load_user(db, user.id)
    if db_user.password_hash:
        if not payload.current_password or not verify_password(payload.current_password, db_user.password_hash):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Your current password is incorrect.")
        if payload.current_password == payload.new_password:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Your new password must be different from your current password.",
            )
    db_user.password_hash = hash_password(payload.new_password)
    db_user.force_password_reset = False
    db_user.updated_at = utcnow()
    current_sid = getattr(request.state, "session_id", None)
    others = db.scalars(
        select(UserSession).where(
            UserSession.user_id == user.id,
            UserSession.revoked_at.is_(None),
            UserSession.id != current_sid if current_sid else UserSession.id.is_not(None),
        )
    ).all()
    for session in others:
        session.revoked_at = utcnow()
    db.execute(
        update(ApiKey)
        .where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )
    db.commit()
    return {"message": "Password updated. Other devices have been signed out."}


@router.get("/sessions")
def list_sessions(request: Request, db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    now = utcnow()
    current_sid = getattr(request.state, "session_id", None)
    sessions = db.scalars(
        select(UserSession)
        .where(
            UserSession.user_id == user.id,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > now,
        )
        .order_by(UserSession.last_used_at.desc())
    ).all()
    items = [session_out(s, current_session_id=current_sid) for s in sessions]
    return {"items": items}


@router.delete("/sessions/{session_id}")
def revoke_session(
    session_id: str,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    session = db.get(UserSession, session_id)
    if session is None or session.user_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")
    if session.revoked_at is None:
        session.revoked_at = utcnow()
        db.commit()
    signed_out = session_id == getattr(request.state, "session_id", None)
    if signed_out:
        clear_auth_cookies(response)
    return {"ok": True, "signed_out": signed_out}


@router.delete("/chats")
def delete_all_chats(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    conversation_ids = [
        row for row in db.scalars(select(Conversation.id).where(Conversation.user_id == user.id)).all()
    ]
    if not conversation_ids:
        return {"ok": True, "deleted": 0}
    db.execute(update(SavedNote).where(SavedNote.user_id == user.id).values(conversation_id=None, message_id=None))
    db.execute(delete(Conversation).where(Conversation.user_id == user.id))
    db.commit()
    return {"ok": True, "deleted": len(conversation_ids)}


@router.get("/export")
def export_account(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> JSONResponse:
    db_user = _load_user(db, user.id)
    collections = db.scalars(select(Collection).where(Collection.user_id == user.id).order_by(Collection.created_at)).all()
    documents = db.scalars(select(Document).where(Document.user_id == user.id).order_by(Document.created_at)).all()
    docs_available = {d.id for d in documents}
    conversations = db.scalars(
        select(Conversation).where(Conversation.user_id == user.id).order_by(Conversation.last_msg_at.desc())
    ).all()
    conv_out: list[dict] = []
    for conv in conversations:
        messages = db.scalars(
            select(Message).where(Message.conversation_id == conv.id).order_by(Message.created_at, Message.id)
        ).all()
        msg_out = [message_out(m, available_doc_ids=docs_available) for m in messages]
        conv_out.append(
            conversation_out(
                conv,
                message_count=len(messages),
                doc_count=len(get_scope_documents(db, user.id, conv)),
                last_message=(messages[-1].content[:160] if messages else None),
                documents=None,
            )
            | {"messages": msg_out}
        )
    notes = db.scalars(select(SavedNote).where(SavedNote.user_id == user.id).order_by(SavedNote.created_at.desc())).all()
    quizzes = db.scalars(
        select(QuizAttempt).where(QuizAttempt.user_id == user.id).order_by(QuizAttempt.started_at.asc())
    ).all()
    decks = db.scalars(
        select(FlashcardDeck).where(FlashcardDeck.user_id == user.id).order_by(FlashcardDeck.created_at.asc())
    ).all()
    cards = db.scalars(
        select(Flashcard).where(Flashcard.user_id == user.id).order_by(Flashcard.created_at.asc())
    ).all()
    cards_by_deck: dict[str, list[Flashcard]] = {}
    for card in cards:
        cards_by_deck.setdefault(card.deck_id, []).append(card)
    payload = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "user": user_out(db_user, used_bytes=storage_used_bytes(db, db_user.id)),
        "collections": [collection_out(c) for c in collections],
        "documents": [document_out(d) for d in documents],
        "conversations": conv_out,
        "saved_answers": [saved_out(n, available_doc_ids=docs_available) for n in notes],
        "quiz_attempts": [
            {
                "id": q.id,
                "title": q.title,
                "config": q.config or {},
                "questions": q.questions or [],
                "answers": q.answers,
                "status": q.status,
                "score": q.score,
                "total": q.total,
                "percentage": q.percentage,
                "started_at": iso(q.started_at),
                "completed_at": iso(q.completed_at),
            }
            for q in quizzes
        ],
        "flashcard_decks": [
            {
                "id": deck.id,
                "title": deck.title,
                "description": deck.description,
                "document_id": deck.document_id,
                "created_at": iso(deck.created_at),
                "cards": [
                    {
                        "id": card.id,
                        "front": card.front,
                        "back": card.back,
                        "page_number": card.page_number,
                        "interval_days": card.interval_days,
                        "ease_factor": card.ease_factor,
                        "repetitions": card.repetitions,
                        "next_review_at": iso(card.next_review_at),
                    }
                    for card in cards_by_deck.get(deck.id, [])
                ],
            }
            for deck in decks
        ],
    }
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    filename = f"pdfchat-export-{datetime.now(timezone.utc).strftime('%Y%m%d')}.json"
    return JSONResponse(
        content=json.loads(body),
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/activities")
def list_activities(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict:
    """Recent workspace events for the notification/activity feed."""
    from app.models import Document as DocModel

    items: list[dict] = []
    for doc in db.scalars(
        select(DocModel).where(DocModel.user_id == user.id).order_by(DocModel.updated_at.desc()).limit(8)
    ).all():
        status_tone = "success" if doc.status == "ready" else "error" if doc.status == "failed" else "info"
        items.append(
            {
                "id": f"doc-{doc.id}",
                "kind": "document",
                "title": doc.title,
                "detail": "Ready for chat" if doc.status == "ready" else (doc.error_message or doc.status),
                "status": status_tone,
                "is_read": True,
                "created_at": iso(doc.updated_at or doc.created_at),
            }
        )
    for note in db.scalars(
        select(SavedNote).where(SavedNote.user_id == user.id).order_by(SavedNote.created_at.desc()).limit(4)
    ).all():
        items.append(
            {
                "id": f"note-{note.id}",
                "kind": "note",
                "title": note.title or "Saved answer",
                "detail": "Saved to bookmarks",
                "status": "success",
                "is_read": True,
                "created_at": iso(note.created_at),
            }
        )
    items.sort(key=lambda item: item["created_at"] or "", reverse=True)
    return {"items": items[:10]}


@router.delete("")
def delete_account(
    payload: DeleteAccountRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    enforce_rate_limit(request, "me:delete", 10, 900, suffix=user.id)
    if getattr(request.state, "impersonator_id", None):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can't delete the account while impersonating it.",
        )
    db_user = _load_user(db, user.id)
    if db_user.password_hash:
        if not payload.password or not verify_password(payload.password, db_user.password_hash):
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Your password is incorrect.")
    enforce_last_super_admin(db, db_user, new_status="deleted")
    storage_keys = list(db.scalars(select(Document.storage_key).where(Document.user_id == user.id)).all())
    # ORM-level cascade removes conversations/messages/citations/notes/sessions; DB FKs cascade
    # documents, chunks, ingestion jobs and collection links.
    db.delete(db_user)
    db.commit()
    storage = get_storage()
    for key in storage_keys:
        try:
            storage.delete(key)
        except Exception:
            pass
    clear_auth_cookies(response)
    return {"ok": True}
