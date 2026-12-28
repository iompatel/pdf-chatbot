from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, selectinload

from app.api.deps import (
    client_ip,
    device_label,
    enforce_last_super_admin,
    enforce_rate_limit,
    get_current_user,
    reject_impersonation,
    validate_avatar_url,
)
from app.core.config import get_settings
from app.core.db import get_db
from app.core.security import (
    clear_auth_cookies,
    create_access_token,
    generate_token,
    hash_password,
    hash_token,
    set_auth_cookies,
    verify_password,
)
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
    PasswordResetToken,
    QuizAttempt,
    SavedNote,
    STAFF_ROLES,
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
from app.services.access import accessible_documents_clause
from app.services.audit import record_audit
from app.services.email import send_password_changed_email, send_password_reset_email
from app.services.runtime_config import get_setting

logger = logging.getLogger(__name__)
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
    return {
        "user": user_out(user, used_bytes=storage_used_bytes(db, user.id)),
        "impersonating": _impersonation_info(request, db),
    }


@router.patch("")
def update_me(
    payload: UserUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    reject_impersonation(request)
    db_user = _load_user(db, user.id)
    fields = payload.model_fields_set
    if "full_name" in fields and payload.full_name is not None:
        db_user.full_name = payload.full_name
    if "avatar_url" in fields:
        raw_avatar = (payload.avatar_url or "").strip()
        if raw_avatar:
            safe_avatar = validate_avatar_url(raw_avatar)
            if safe_avatar is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail="Avatar URL must be a valid http:// or https:// URL.",
                )
            db_user.avatar_url = safe_avatar
        else:
            db_user.avatar_url = None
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
            if key in {"oauth_provider", "firebase_uid", "google_sub"}
        }
        saved_prefs = validated_prefs.model_dump()
        saved_prefs.update(stored_extra)
        db_user.preferences = saved_prefs
    db_user.updated_at = utcnow()
    db.commit()
    db.refresh(db_user)
    from app.services.events import publish_event

    publish_event(db_user.id, "profile.updated", {"user_id": db_user.id})
    return {"user": user_out(db_user, used_bytes=storage_used_bytes(db, db_user.id))}


@router.post("/change-password/request-link")
def request_password_change_link(
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Email a single-use 30-minute link to change the signed-in user's password."""
    reject_impersonation(request)
    enforce_rate_limit(request, "me:password:link", 5, 900, suffix=user.id)
    response.headers["Cache-Control"] = "no-store"
    db_user = _load_user(db, user.id)
    if (db_user.role or "user") in STAFF_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Staff accounts must change passwords from the Admin Console.",
        )
    if (db_user.status or "active") in {"suspended", "deleted"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This account cannot request a password change link right now.",
        )
    settings = get_settings()
    now = utcnow()
    db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == db_user.id,
            PasswordResetToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    token = generate_token(32)
    db.add(
        PasswordResetToken(
            user_id=db_user.id,
            token_hash=hash_token(token),
            expires_at=now + timedelta(minutes=30),
        )
    )
    record_audit(
        db,
        actor=db_user,
        action="me.password_change_link_requested",
        target_type="user",
        target_id=db_user.id,
        request=request,
    )
    db.commit()

    reset_url = f"{settings.frontend_url}/reset-password?token={quote(token)}"
    data: dict[str, Any] = {
        "message": f"We sent a single-use password change link to {db_user.email}. It expires in 30 minutes.",
        "expires_in_minutes": 30,
    }
    smtp_configured = bool(get_setting(db, "smtp_host", settings.smtp_host))
    if smtp_configured:
        background_tasks.add_task(send_password_reset_email, db_user.email, reset_url)
    elif not settings.is_production:
        data["reset_token"] = token
        data["reset_url"] = reset_url
    return data


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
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
    now = utcnow()
    db_user.password_hash = hash_password(payload.new_password)
    db_user.force_password_reset = False
    db_user.updated_at = now
    # Revoke every existing session (including the current one) and API key, then rotate
    # into a fresh session and CSRF token for this browser.
    db.execute(
        update(UserSession)
        .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    db.execute(
        update(ApiKey)
        .where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))
        .values(revoked_at=now)
    )
    settings = get_settings()
    raw_refresh = generate_token(48)
    expires_at = now + timedelta(days=settings.refresh_token_expire_days)
    ua = request.headers.get("user-agent", "")
    new_session = UserSession(
        user_id=db_user.id,
        refresh_token_hash=hash_token(raw_refresh),
        device_label=device_label(ua),
        user_agent=ua,
        ip_address=client_ip(request),
        expires_at=expires_at,
        last_used_at=now,
        created_at=now,
    )
    db.add(new_session)
    db.flush()
    access_token = create_access_token(db_user.id, new_session.id, settings)
    record_audit(
        db,
        actor=db_user,
        action="me.password_changed",
        target_type="user",
        target_id=db_user.id,
        request=request,
    )
    db.commit()
    if bool(get_setting(db, "smtp_host", settings.smtp_host)):
        background_tasks.add_task(
            send_password_changed_email,
            db_user.email,
            f"{settings.frontend_url}/forgot-password",
        )
    response.headers["Cache-Control"] = "no-store"
    csrf = set_auth_cookies(
        response,
        access_token=access_token,
        refresh_token=raw_refresh,
        refresh_expires_at=expires_at,
        settings=settings,
    )
    return {
        "message": "Password updated. Other devices have been signed out.",
        "csrf_token": csrf,
    }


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
    reject_impersonation(request)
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
def delete_all_chats(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    reject_impersonation(request)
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
def export_account(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> JSONResponse:
    enforce_rate_limit(request, "me:export", 10, 3600, suffix=user.id)
    db_user = _load_user(db, user.id)
    impersonator_id = getattr(request.state, "impersonator_id", None)
    if impersonator_id:
        actor = db.get(User, impersonator_id)
        record_audit(
            db,
            actor=actor,
            action="user.export",
            target_type="user",
            target_id=db_user.id,
            after={"impersonated_email": db_user.email},
            request=request,
        )
        db.commit()
    collections = db.scalars(select(Collection).where(Collection.user_id == user.id).order_by(Collection.created_at)).all()
    documents = db.scalars(select(Document).where(Document.user_id == user.id).order_by(Document.created_at)).all()
    docs_available = {d.id for d in documents}
    conversations = db.scalars(
        select(Conversation).where(Conversation.user_id == user.id).order_by(Conversation.last_msg_at.desc())
    ).all()
    conv_ids = [c.id for c in conversations]
    messages_by_conv: dict[str, list[Message]] = {}
    selected_docs_by_conv: dict[str, set[str]] = {}
    ready_doc_ids: set[str] = set()
    ready_docs_by_collection: dict[str, int] = {}
    if conversations:
        all_messages = db.scalars(
            select(Message)
            .options(selectinload(Message.citations))
            .where(Message.conversation_id.in_(conv_ids))
            .order_by(Message.created_at, Message.id)
        ).all()
        for msg in all_messages:
            messages_by_conv.setdefault(msg.conversation_id, []).append(msg)
        ready_rows = db.execute(
            select(Document.id, Document.collection_id).where(
                Document.status == "ready",
                accessible_documents_clause(user.id),
            )
        ).all()
        for doc_id, col_id in ready_rows:
            ready_doc_ids.add(doc_id)
            if col_id:
                ready_docs_by_collection[col_id] = ready_docs_by_collection.get(col_id, 0) + 1
        cd_rows = db.execute(
            select(ConversationDocument.conversation_id, ConversationDocument.document_id).where(
                ConversationDocument.conversation_id.in_(conv_ids)
            )
        ).all()
        for cid, did in cd_rows:
            if did in ready_doc_ids:
                selected_docs_by_conv.setdefault(cid, set()).add(did)
    conv_out: list[dict] = []
    for conv in conversations:
        messages = messages_by_conv.get(conv.id, [])
        if conv.scope_mode == "all":
            doc_count = len(ready_doc_ids)
        elif conv.scope_mode == "collection":
            doc_count = ready_docs_by_collection.get(conv.collection_id, 0) if conv.collection_id else 0
        else:
            doc_count = len(selected_docs_by_conv.get(conv.id, set()))
        msg_out = [message_out(m, available_doc_ids=docs_available) for m in messages]
        conv_out.append(
            conversation_out(
                conv,
                message_count=len(messages),
                doc_count=doc_count,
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
    api_prefix = get_settings().api_prefix.rstrip("/")
    payload = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "user": user_out(db_user, used_bytes=storage_used_bytes(db, db_user.id)),
        "collections": [collection_out(c) for c in collections],
        "documents": [document_out(d, api_prefix=api_prefix) for d in documents],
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
    filename = f"pdfchat-export-{datetime.now(timezone.utc).strftime('%Y%m%d')}.json"
    return JSONResponse(
        content=payload,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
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
    else:
        if not payload.password or payload.password.strip().lower() != (db_user.email or "").strip().lower():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Type your account email to confirm account deletion.",
            )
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
            logger.warning("Failed to delete storage object %s during account deletion", key, exc_info=True)
    clear_auth_cookies(response)
    return {"ok": True}
