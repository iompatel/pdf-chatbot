from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.api.deps import ensure_can_manage_user, manageable_owner_clause, require_admin
from app.core.db import get_db
from app.models import (
    Document,
    Flashcard,
    FlashcardDeck,
    ShareLink,
    User,
    Workspace,
    WorkspaceInvite,
    WorkspaceMember,
    utcnow,
)
from app.serializers import iso
from app.services.audit import record_audit
from app.services.retrieval import (
    invalidate_retrieval_cache_for_users,
    workspace_member_user_ids,
)
from app.core.sql_utils import like_pattern

router = APIRouter(prefix="/admin", tags=["admin-platform"])


class AdminWorkspaceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)
    is_suspended: bool | None = None


@router.get("/shares")
def admin_list_shares(
    search: str | None = Query(default=None, max_length=200),
    resource_type: str | None = Query(default=None),
    active: bool | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    filters = []
    visibility = manageable_owner_clause(actor, ShareLink.owner_id)
    if visibility is not None:
        filters.append(visibility)
    if search and search.strip():
        needle = like_pattern(search.strip())
        filters.append(or_(User.email.ilike(needle, escape="\\"), User.full_name.ilike(needle, escape="\\")))
    if resource_type:
        filters.append(ShareLink.resource_type == resource_type)
    now = utcnow()
    if active is True:
        filters.extend([ShareLink.revoked_at.is_(None), or_(ShareLink.expires_at.is_(None), ShareLink.expires_at > now)])
    elif active is False:
        filters.append(or_(ShareLink.revoked_at.is_not(None), ShareLink.expires_at <= now))
    total = int(
        db.scalar(select(func.count(ShareLink.id)).join(User, User.id == ShareLink.owner_id).where(*filters))
        or 0
    )
    rows = db.execute(
        select(ShareLink, User.id, User.email, User.full_name)
        .join(User, User.id == ShareLink.owner_id)
        .where(*filters)
        .order_by(ShareLink.created_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return {
        "items": [
            {
                "id": link.id,
                "resource_type": link.resource_type,
                "resource_id": link.resource_id,
                "owner": {"id": uid, "email": uemail, "full_name": ufull_name},
                "has_password": bool(link.password_hash),
                "expires_at": iso(link.expires_at),
                "revoked_at": iso(link.revoked_at),
                "view_count": link.view_count,
                "created_at": iso(link.created_at),
                "active": link.revoked_at is None and (link.expires_at is None or link.expires_at > now),
            }
            for link, uid, uemail, ufull_name in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.delete("/shares/{share_id}")
def admin_revoke_share(
    share_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    link = db.get(ShareLink, share_id)
    if link is None:
        raise HTTPException(status_code=404, detail="Share link not found.")
    link_owner = db.get(User, link.owner_id)
    if link_owner is not None:
        ensure_can_manage_user(actor, link_owner)
    before = {"revoked_at": iso(link.revoked_at), "active": link.revoked_at is None}
    if link.revoked_at is None:
        link.revoked_at = utcnow()
    record_audit(
        db,
        actor=actor,
        action="share.revoked",
        target_type="share_link",
        target_id=link.id,
        before=before,
        after={"revoked_at": iso(link.revoked_at), "active": False},
        request=request,
    )
    db.commit()
    return {"ok": True}


@router.get("/flashcards/decks")
def admin_list_decks(
    search: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    filters = []
    visibility = manageable_owner_clause(actor, FlashcardDeck.user_id)
    if visibility is not None:
        filters.append(visibility)
    if search and search.strip():
        needle = like_pattern(search.strip())
        filters.append(
            or_(
                FlashcardDeck.title.ilike(needle, escape="\\"),
                User.email.ilike(needle, escape="\\"),
                User.full_name.ilike(needle, escape="\\"),
            )
        )
    total = int(
        db.scalar(select(func.count(FlashcardDeck.id)).join(User, User.id == FlashcardDeck.user_id).where(*filters))
        or 0
    )
    rows = db.execute(
        select(FlashcardDeck, User.id, User.email, User.full_name)
        .join(User, User.id == FlashcardDeck.user_id)
        .where(*filters)
        .order_by(FlashcardDeck.updated_at.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    counts = dict(
        db.execute(
            select(Flashcard.deck_id, func.count(Flashcard.id))
            .where(Flashcard.deck_id.in_([deck.id for deck, *_ in rows]))
            .group_by(Flashcard.deck_id)
        ).all()
    ) if rows else {}
    return {
        "items": [
            {
                "id": deck.id,
                "title": deck.title,
                "description": deck.description,
                "document_id": deck.document_id,
                "owner": {"id": uid, "email": uemail, "full_name": ufull_name},
                "card_count": int(counts.get(deck.id, 0)),
                "created_at": iso(deck.created_at),
                "updated_at": iso(deck.updated_at),
            }
            for deck, uid, uemail, ufull_name in rows
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.delete("/flashcards/decks/{deck_id}")
def admin_delete_deck(
    deck_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    deck = db.get(FlashcardDeck, deck_id)
    if deck is None:
        raise HTTPException(status_code=404, detail="Flashcard deck not found.")
    deck_owner = db.get(User, deck.user_id)
    if deck_owner is not None:
        ensure_can_manage_user(actor, deck_owner)
    before = {"title": deck.title, "owner_id": deck.user_id}
    db.delete(deck)
    record_audit(
        db,
        actor=actor,
        action="flashcard_deck.deleted",
        target_type="flashcard_deck",
        target_id=deck_id,
        before=before,
        request=request,
    )
    db.commit()
    return {"ok": True}


@router.get("/workspaces")
def admin_list_workspaces(
    search: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    stmt = select(Workspace)
    visibility = manageable_owner_clause(actor, Workspace.owner_id)
    if visibility is not None:
        stmt = stmt.where(visibility)
    if search and search.strip():
        needle = like_pattern(search.strip())
        stmt = stmt.where(or_(Workspace.name.ilike(needle, escape="\\"), Workspace.slug.ilike(needle, escape="\\")))
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    workspaces = list(db.scalars(stmt.order_by(Workspace.created_at.desc()).limit(limit).offset(offset)).all())
    ids = [ws.id for ws in workspaces]
    member_counts = dict(
        db.execute(
            select(WorkspaceMember.workspace_id, func.count(WorkspaceMember.user_id))
            .where(WorkspaceMember.workspace_id.in_(ids))
            .group_by(WorkspaceMember.workspace_id)
        ).all()
    ) if ids else {}
    doc_counts = dict(
        db.execute(
            select(Document.workspace_id, func.count(Document.id))
            .where(Document.workspace_id.in_(ids))
            .group_by(Document.workspace_id)
        ).all()
    ) if ids else {}
    now = utcnow()
    pending_invites = dict(
        db.execute(
            select(WorkspaceInvite.workspace_id, func.count(WorkspaceInvite.id))
            .where(
                WorkspaceInvite.workspace_id.in_(ids),
                WorkspaceInvite.accepted_at.is_(None),
                or_(WorkspaceInvite.expires_at.is_(None), WorkspaceInvite.expires_at > now),
            )
            .group_by(WorkspaceInvite.workspace_id)
        ).all()
    ) if ids else {}
    return {
        "items": [
            {
                "id": ws.id,
                "name": ws.name,
                "slug": ws.slug,
                "owner_id": ws.owner_id,
                "is_suspended": ws.is_suspended,
                "member_count": int(member_counts.get(ws.id, 0)),
                "document_count": int(doc_counts.get(ws.id, 0)),
                "pending_invites": int(pending_invites.get(ws.id, 0)),
                "created_at": iso(ws.created_at),
                "updated_at": iso(ws.updated_at),
            }
            for ws in workspaces
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.patch("/workspaces/{workspace_id}")
def admin_update_workspace(
    workspace_id: str,
    payload: AdminWorkspaceUpdate,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    ws = db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    ws_owner = db.get(User, ws.owner_id)
    if ws_owner is not None:
        ensure_can_manage_user(actor, ws_owner)
    before = {"name": ws.name, "is_suspended": ws.is_suspended}
    fields = payload.model_fields_set
    suspension_changed = (
        "is_suspended" in fields
        and payload.is_suspended is not None
        and bool(payload.is_suspended) != bool(ws.is_suspended)
    )
    if "name" in fields and payload.name is not None:
        cleaned_name = " ".join(payload.name.split())[:160]
        if not cleaned_name:
            raise HTTPException(status_code=422, detail="Workspace name cannot be empty.")
        ws.name = cleaned_name
    if "is_suspended" in fields and payload.is_suspended is not None:
        ws.is_suspended = payload.is_suspended
    ws.updated_at = utcnow()
    affected = workspace_member_user_ids(db, [ws.id]) if suspension_changed else set()
    record_audit(
        db,
        actor=actor,
        action="workspace.updated",
        target_type="workspace",
        target_id=ws.id,
        before=before,
        after={"name": ws.name, "is_suspended": ws.is_suspended},
        request=request,
    )
    db.commit()
    if suspension_changed:
        invalidate_retrieval_cache_for_users(affected)
    db.refresh(ws)
    return {
        "workspace": {
            "id": ws.id,
            "name": ws.name,
            "slug": ws.slug,
            "owner_id": ws.owner_id,
            "is_suspended": ws.is_suspended,
            "created_at": iso(ws.created_at),
            "updated_at": iso(ws.updated_at),
        }
    }


@router.delete("/workspaces/{workspace_id}")
def admin_delete_workspace(
    workspace_id: str,
    request: Request,
    db: Session = Depends(get_db),
    actor: User = Depends(require_admin),
) -> dict[str, Any]:
    ws = db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    ws_owner = db.get(User, ws.owner_id)
    if ws_owner is not None:
        ensure_can_manage_user(actor, ws_owner)
    before = {"name": ws.name, "slug": ws.slug, "owner_id": ws.owner_id}
    affected = workspace_member_user_ids(db, [ws.id])
    db.delete(ws)
    record_audit(
        db,
        actor=actor,
        action="workspace.deleted",
        target_type="workspace",
        target_id=workspace_id,
        before=before,
        request=request,
    )
    db.commit()
    invalidate_retrieval_cache_for_users(affected)
    return {"ok": True}
