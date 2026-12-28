from __future__ import annotations

from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, selectinload

from app.api.deps import client_ip, enforce_rate_limit, get_current_user
from app.core.db import get_db
from app.core.security import generate_token, hash_password, hash_token, verify_password
from app.models import (
    Collection,
    Conversation,
    Document,
    Message,
    QuizAttempt,
    SavedNote,
    ShareLink,
    User,
    utcnow,
)
from app.serializers import iso, saved_out
from app.services.quiz_generator import public_question
from app.services.webhooks import dispatch_event_async

router = APIRouter(tags=["shares"])

RESOURCE_TYPES = {"conversation", "saved_note", "quiz", "document", "collection"}


class ShareCreate(BaseModel):
    resource_type: Literal["conversation", "saved_note", "quiz", "document", "collection"]
    resource_id: str
    password: str | None = Field(default=None, min_length=8, max_length=200)
    expires_in_days: int | None = Field(default=7, ge=1, le=365)


def _share_out(link: ShareLink, *, token: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": link.id,
        "resource_type": link.resource_type,
        "resource_id": link.resource_id,
        "has_password": bool(link.password_hash),
        "expires_at": iso(link.expires_at),
        "revoked_at": iso(link.revoked_at),
        "view_count": link.view_count,
        "created_at": iso(link.created_at),
        "active": link.revoked_at is None and (link.expires_at is None or link.expires_at > utcnow()),
    }
    if token is not None:
        payload["token"] = token
        payload["url"] = f"/share/{token}"
    return payload


def _check_resource(db: Session, user: User, resource_type: str, resource_id: str) -> None:
    model = {
        "conversation": Conversation,
        "saved_note": SavedNote,
        "quiz": QuizAttempt,
        "document": Document,
        "collection": Collection,
    }[resource_type]
    obj = db.get(model, resource_id)
    if obj is None or obj.user_id != user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Shared resource not found.")


@router.post("/shares", status_code=status.HTTP_201_CREATED)
def create_share(
    payload: ShareCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    enforce_rate_limit(request, "shares:create", 30, 3600, suffix=user.id)
    _check_resource(db, user, payload.resource_type, payload.resource_id)
    token = generate_token(32)
    link = ShareLink(
        token_hash=hash_token(token),
        owner_id=user.id,
        resource_type=payload.resource_type,
        resource_id=payload.resource_id,
        password_hash=hash_password(payload.password) if payload.password else None,
        expires_at=utcnow() + timedelta(days=payload.expires_in_days) if payload.expires_in_days else None,
    )
    db.add(link)
    db.commit()
    db.refresh(link)
    dispatch_event_async(
        user.id,
        "share.created",
        {"share_id": link.id, "resource_type": link.resource_type, "resource_id": link.resource_id},
    )
    return {"share": _share_out(link, token=token)}


@router.get("/shares")
def list_shares(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    base = select(ShareLink).where(ShareLink.owner_id == user.id)
    total = int(db.scalar(select(func.count()).select_from(base.subquery())) or 0)
    links = db.scalars(
        base.order_by(ShareLink.created_at.desc(), ShareLink.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return {
        "items": [_share_out(link) for link in links],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.delete("/shares/{share_id}")
def revoke_share(
    share_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    link = db.get(ShareLink, share_id)
    if link is None or link.owner_id != user.id:
        raise HTTPException(status_code=404, detail="Share link not found.")
    if link.revoked_at is None:
        link.revoked_at = utcnow()
        db.commit()
    return {"ok": True}


def _sharable_payload(db: Session, link: ShareLink) -> dict[str, Any]:
    if link.resource_type == "conversation":
        conv = db.get(Conversation, link.resource_id or "")
        if conv is None:
            raise HTTPException(status_code=404, detail="Shared conversation is no longer available.")
        messages = db.scalars(
            select(Message)
            .options(selectinload(Message.citations))
            .where(Message.conversation_id == conv.id)
            .order_by(Message.created_at.asc())
        ).all()
        return {
            "type": "conversation",
            "title": conv.title,
            "created_at": iso(conv.created_at),
            "messages": [
                {
                    "id": m.id,
                    "role": m.role,
                    "content": m.content,
                    "created_at": iso(m.created_at),
                    "suggested_followups": list(m.suggested_followups or []),
                    "grounding": m.grounding_json,
                    "citations": [
                        {
                            "citation_num": c.citation_num,
                            "document_name": c.document_name,
                            "page": c.page_number,
                            "section": c.section_title,
                            "snippet": c.snippet,
                        }
                        for c in m.citations
                    ],
                }
                for m in messages
            ],
        }
    if link.resource_type == "saved_note":
        note = db.get(SavedNote, link.resource_id or "")
        if note is None:
            raise HTTPException(status_code=404, detail="Shared note is no longer available.")
        shared = saved_out(note, available_doc_ids=None)
        for key in ("id", "user_id", "message_id", "conversation_id", "folder"):
            shared.pop(key, None)
        if isinstance(shared.get("citations"), list):
            sanitized_citations = []
            for cit in shared["citations"]:
                if isinstance(cit, dict):
                    clean_cit = {
                        k: v for k, v in cit.items() if k not in {"document_id", "chunk_id"}
                    }
                    sanitized_citations.append(clean_cit)
            shared["citations"] = sanitized_citations
        return {"type": "saved_note", **shared}
    if link.resource_type == "quiz":
        attempt = db.get(QuizAttempt, link.resource_id or "")
        if attempt is None:
            raise HTTPException(status_code=404, detail="Shared quiz is no longer available.")
        return {
            "type": "quiz",
            "id": attempt.id,
            "title": attempt.title,
            "status": attempt.status,
            "score": attempt.score,
            "total": attempt.total,
            "percentage": attempt.percentage,
            "created_at": iso(attempt.started_at),
            "questions": [public_question(q) for q in (attempt.questions or [])],
        }
    if link.resource_type == "document":
        doc = db.get(Document, link.resource_id or "")
        if doc is None or doc.status != "ready":
            raise HTTPException(status_code=404, detail="Shared document is no longer available.")
        return {
            "type": "document",
            "id": doc.id,
            "title": doc.title,
            "page_count": doc.page_count,
            "summary_text": doc.summary_text,
            "insights": doc.insights_json or {},
            "starter_questions": list(doc.starter_questions or []),
            "tags": list(doc.tags or []),
            "created_at": iso(doc.created_at),
        }
    collection = db.get(Collection, link.resource_id or "")
    if collection is None:
        raise HTTPException(status_code=404, detail="Shared collection is no longer available.")
    docs = db.scalars(
        select(Document)
        .where(
            Document.collection_id == collection.id,
            Document.user_id == link.owner_id,
            Document.status == "ready",
        )
        .order_by(Document.created_at.desc())
    ).all()
    return {
        "type": "collection",
        "id": collection.id,
        "name": collection.name,
        "documents": [
            {
                "id": d.id,
                "title": d.title,
                "page_count": d.page_count,
                "summary_text": d.summary_text,
                "tags": list(d.tags or []),
            }
            for d in docs
        ],
    }


class ShareViewRequest(BaseModel):
    password: str | None = Field(default=None, max_length=200)


def _view_share(
    token: str,
    request: Request,
    response: Response,
    db: Session,
    password: str | None,
) -> dict[str, Any]:
    token_hash = hash_token(token)
    token_bucket = token_hash[:16]
    enforce_rate_limit(request, "share:view:ip", 60, 900)
    enforce_rate_limit(request, "share:view:token", 100, 900, suffix=token_bucket)
    enforce_rate_limit(
        request,
        "share:view",
        20,
        900,
        suffix=f"{token_bucket}:{client_ip(request)}",
    )
    response.headers["Cache-Control"] = "no-store"
    if password is not None and len(password) > 200:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Password is too long.")
    link = db.scalar(select(ShareLink).where(ShareLink.token_hash == token_hash))
    if link is None:
        raise HTTPException(status_code=404, detail="Share link not found.")
    owner = db.get(User, link.owner_id)
    if owner is None or (owner.status or "active") != "active":
        raise HTTPException(status_code=410, detail="This share link is no longer available.")
    if link.revoked_at is not None:
        raise HTTPException(status_code=410, detail="This share link has been revoked.")
    if link.expires_at is not None and link.expires_at <= utcnow():
        raise HTTPException(status_code=410, detail="This share link has expired.")
    if link.password_hash:
        if not password:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="password_required",
                headers={"X-Share-Password-Required": "1"},
            )
        enforce_rate_limit(request, "share:pw:token", 15, 900, suffix=token_bucket)
        if not verify_password(password, link.password_hash):
            raise HTTPException(status_code=401, detail="invalid_password")
    payload = _sharable_payload(db, link)
    view_count = int(
        db.scalar(
            update(ShareLink)
            .where(ShareLink.id == link.id)
            .values(view_count=ShareLink.view_count + 1)
            .returning(ShareLink.view_count)
        )
        or 0
    )
    db.commit()
    return {
        "resource": payload,
        "view_count": view_count,
        "expires_at": iso(link.expires_at),
        "shared_at": iso(link.created_at),
    }


@router.post("/share/{token}")
def view_share_post(
    token: str,
    request: Request,
    response: Response,
    payload: ShareViewRequest | None = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _view_share(token, request, response, db, payload.password if payload else None)


@router.get("/share/{token}")
def view_share(
    token: str,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    # Passwords are accepted via header or the POST body above, never the URL query string.
    return _view_share(token, request, response, db, request.headers.get("x-share-password"))
