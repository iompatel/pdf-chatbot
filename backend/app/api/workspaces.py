from __future__ import annotations

import re
import uuid
from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import delete as sa_delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import enforce_rate_limit, get_current_user
from app.core.db import get_db
from app.core.security import generate_token, hash_token
from app.models import (
    Document,
    User,
    Workspace,
    WorkspaceInvite,
    WorkspaceMember,
    utcnow,
)
from app.serializers import iso
from app.services.limits import _sqlite_upload_lock
from app.services.retrieval import (
    invalidate_retrieval_cache_for_users,
    invalidate_retrieval_cache_for_workspace,
    workspace_member_user_ids,
)

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=160)


class WorkspaceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=160)


class MemberAdd(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: Literal["editor", "viewer"] = "viewer"


class MemberUpdate(BaseModel):
    role: Literal["editor", "viewer"]


class InviteCreate(BaseModel):
    email: str = Field(min_length=3, max_length=320)
    role: Literal["editor", "viewer"] = "viewer"
    expires_in_days: int = Field(default=7, ge=1, le=60)


class InviteAccept(BaseModel):
    token: str = Field(min_length=8, max_length=200)


def _unique_slug(db: Session, name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:64] or "workspace"
    candidate = base
    for _ in range(5):
        if db.scalar(select(Workspace.id).where(Workspace.slug == candidate)) is None:
            return candidate
        candidate = f"{base}-{uuid.uuid4().hex[:6]}"
    return f"{base}-{uuid.uuid4().hex[:10]}"


def _member_count(db: Session, workspace_id: str) -> int:
    return int(
        db.scalar(select(func.count(WorkspaceMember.user_id)).where(WorkspaceMember.workspace_id == workspace_id))
        or 0
    )


def _doc_count(db: Session, workspace_id: str) -> int:
    return int(
        db.scalar(select(func.count(Document.id)).where(Document.workspace_id == workspace_id)) or 0
    )


def _workspace_out(
    db: Session,
    ws: Workspace,
    role: str,
    *,
    member_count: int | None = None,
    document_count: int | None = None,
) -> dict[str, Any]:
    return {
        "id": ws.id,
        "name": ws.name,
        "slug": ws.slug,
        "owner_id": ws.owner_id,
        "storage_quota_bytes": ws.storage_quota_bytes,
        "is_suspended": ws.is_suspended,
        "role": role,
        "member_count": member_count if member_count is not None else _member_count(db, ws.id),
        "document_count": document_count if document_count is not None else _doc_count(db, ws.id),
        "created_at": iso(ws.created_at),
        "updated_at": iso(ws.updated_at),
    }


def _get_workspace(db: Session, workspace_id: str) -> Workspace:
    ws = db.get(Workspace, workspace_id)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    return ws


def _membership(db: Session, workspace_id: str, user_id: str) -> WorkspaceMember | None:
    return db.get(WorkspaceMember, {"workspace_id": workspace_id, "user_id": user_id})


def _require_member(db: Session, workspace_id: str, user: User) -> tuple[Workspace, WorkspaceMember]:
    ws = _get_workspace(db, workspace_id)
    member = _membership(db, ws.id, user.id)
    if member is None:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    if ws.is_suspended:
        raise HTTPException(status_code=403, detail="This workspace is suspended.")
    return ws, member


def _require_role(db: Session, workspace_id: str, user: User, roles: set[str]) -> tuple[Workspace, WorkspaceMember]:
    ws, member = _require_member(db, workspace_id, user)
    effective = "owner" if ws.owner_id == user.id else member.role
    if effective not in roles:
        raise HTTPException(status_code=403, detail="You do not have permission to perform this action.")
    return ws, member


def _invite_out(invite: WorkspaceInvite) -> dict[str, Any]:
    return {
        "id": invite.id,
        "workspace_id": invite.workspace_id,
        "email": invite.email,
        "role": invite.role,
        "expires_at": iso(invite.expires_at),
        "accepted_at": iso(invite.accepted_at),
        "created_at": iso(invite.created_at),
        "pending": invite.accepted_at is None and (invite.expires_at is None or invite.expires_at > utcnow()),
    }


@router.get("")
def list_workspaces(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    rows = db.execute(
        select(Workspace, WorkspaceMember.role)
        .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
        .where(WorkspaceMember.user_id == user.id)
        .order_by(Workspace.created_at.desc())
    ).all()
    ids = [ws.id for ws, _role in rows]
    if not ids:
        return {"items": []}
    member_counts = dict(
        db.execute(
            select(WorkspaceMember.workspace_id, func.count(WorkspaceMember.user_id))
            .where(WorkspaceMember.workspace_id.in_(ids))
            .group_by(WorkspaceMember.workspace_id)
        ).all()
    )
    doc_counts = dict(
        db.execute(
            select(Document.workspace_id, func.count(Document.id))
            .where(Document.workspace_id.in_(ids))
            .group_by(Document.workspace_id)
        ).all()
    )
    return {
        "items": [
            _workspace_out(
                db,
                ws,
                "owner" if ws.owner_id == user.id else role,
                member_count=int(member_counts.get(ws.id, 0)),
                document_count=int(doc_counts.get(ws.id, 0)),
            )
            for ws, role in rows
        ]
    }


@router.post("", status_code=status.HTTP_201_CREATED)
def create_workspace(
    payload: WorkspaceCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    name = " ".join(payload.name.split())
    if not name:
        raise HTTPException(status_code=422, detail="Workspace name is required.")
    ws = Workspace(name=name[:160], slug=_unique_slug(db, name), owner_id=user.id)
    db.add(ws)
    try:
        db.flush()
        db.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="owner"))
        db.commit()
    except IntegrityError:
        db.rollback()
        ws = Workspace(name=name[:160], slug=f"{_unique_slug(db, name)[:50]}-{uuid.uuid4().hex[:8]}", owner_id=user.id)
        db.add(ws)
        db.flush()
        db.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="owner"))
        db.commit()
    db.refresh(ws)
    return {"workspace": _workspace_out(db, ws, "owner", member_count=1, document_count=0)}


@router.get("/invites")
def my_pending_invites(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    now = utcnow()
    invites = db.execute(
        select(WorkspaceInvite, Workspace)
        .join(Workspace, Workspace.id == WorkspaceInvite.workspace_id)
        .where(
            WorkspaceInvite.email == user.email.lower(),
            WorkspaceInvite.accepted_at.is_(None),
        )
        .order_by(WorkspaceInvite.created_at.desc())
    ).all()
    items = []
    for invite, ws in invites:
        if invite.expires_at is not None and invite.expires_at <= now:
            continue
        items.append({**_invite_out(invite), "workspace_name": ws.name, "workspace_slug": ws.slug})
    return {"items": items}


def _accept_invite_row(
    db: Session, invite: WorkspaceInvite | None, user: User
) -> dict[str, Any]:
    if invite is None:
        raise HTTPException(status_code=404, detail="Invite not found.")
    if invite.accepted_at is not None:
        raise HTTPException(status_code=409, detail="This invite has already been accepted.")
    if invite.expires_at is not None and invite.expires_at <= utcnow():
        raise HTTPException(status_code=410, detail="This invite has expired.")
    if invite.email.lower() != user.email.lower():
        raise HTTPException(status_code=403, detail="This invite was sent to a different email address.")
    ws = _get_workspace(db, invite.workspace_id)
    if ws.is_suspended:
        raise HTTPException(status_code=403, detail="This workspace is suspended.")
    consumed = db.execute(
        update(WorkspaceInvite)
        .where(WorkspaceInvite.id == invite.id, WorkspaceInvite.accepted_at.is_(None))
        .values(accepted_at=utcnow())
    )
    if consumed.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=409, detail="This invite has already been accepted.")
    member = _membership(db, ws.id, user.id)
    if member is None:
        db.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role=invite.role))
    # An existing member keeps their current role; an old invite must not restore a revoked role.
    effective_role = "owner" if ws.owner_id == user.id else (member.role if member else invite.role)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="This invite has already been accepted.")
    invalidate_retrieval_cache_for_workspace(db, [ws.id])
    return {"workspace": _workspace_out(db, ws, effective_role)}


@router.post("/invites/accept")
def accept_invite(
    payload: InviteAccept,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    invite = db.scalar(
        select(WorkspaceInvite).where(WorkspaceInvite.token_hash == hash_token(payload.token))
    )
    return _accept_invite_row(db, invite, user)


@router.post("/invites/{invite_id}/accept")
def accept_invite_by_id(
    invite_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    invite = db.get(WorkspaceInvite, invite_id)
    return _accept_invite_row(db, invite, user)


@router.get("/{workspace_id}")
def get_workspace(
    workspace_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    ws, member = _require_member(db, workspace_id, user)
    role = "owner" if ws.owner_id == user.id else member.role
    members = db.execute(
        select(WorkspaceMember, User)
        .join(User, User.id == WorkspaceMember.user_id)
        .where(WorkspaceMember.workspace_id == ws.id)
        .order_by(WorkspaceMember.created_at.asc())
    ).all()
    now = utcnow()
    invites: list[WorkspaceInvite] = []
    if role == "owner":
        invites = list(
            db.scalars(
                select(WorkspaceInvite)
                .where(WorkspaceInvite.workspace_id == ws.id, WorkspaceInvite.accepted_at.is_(None))
                .order_by(WorkspaceInvite.created_at.desc())
            ).all()
        )
    docs = db.scalars(
        select(Document)
        .where(Document.workspace_id == ws.id)
        .order_by(Document.created_at.desc())
        .limit(200)
    ).all()
    doc_count = len(docs) if len(docs) < 200 else _doc_count(db, ws.id)
    return {
        "workspace": _workspace_out(db, ws, role, member_count=len(members), document_count=doc_count),
        "members": [
            {
                "user_id": m.user_id,
                "email": u.email,
                "full_name": u.full_name,
                "role": "owner" if u.id == ws.owner_id else m.role,
                "created_at": iso(m.created_at),
            }
            for m, u in members
        ],
        "invites": [
            _invite_out(i) for i in invites if i.expires_at is None or i.expires_at > now
        ],
        "documents": [
            {
                "id": d.id,
                "title": d.title,
                "status": d.status,
                "page_count": d.page_count,
                "owner_id": d.user_id,
                "created_at": iso(d.created_at),
            }
            for d in docs
        ],
    }


@router.patch("/{workspace_id}")
def update_workspace(
    workspace_id: str,
    payload: WorkspaceUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    ws, _member = _require_role(db, workspace_id, user, {"owner"})
    if payload.name is not None:
        name = " ".join(payload.name.split())
        if not name:
            raise HTTPException(status_code=422, detail="Workspace name is required.")
        ws.name = name[:160]
    ws.updated_at = utcnow()
    db.commit()
    db.refresh(ws)
    return {"workspace": _workspace_out(db, ws, "owner", member_count=1, document_count=0)}


@router.delete("/{workspace_id}")
def delete_workspace(
    workspace_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    ws, _member = _require_role(db, workspace_id, user, {"owner"})
    if ws.owner_id != user.id:
        raise HTTPException(status_code=403, detail="Only the workspace owner can delete it.")
    affected = workspace_member_user_ids(db, [ws.id])
    db.delete(ws)
    db.commit()
    invalidate_retrieval_cache_for_users(affected)
    return {"ok": True}


@router.post("/{workspace_id}/members", status_code=status.HTTP_201_CREATED)
def add_member(
    workspace_id: str,
    payload: MemberAdd,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    enforce_rate_limit(request, "workspace:add-member", 20, 3600, suffix=user.id)
    if (user.role or "user") not in {"admin", "super_admin"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only administrators can add members directly. Send a workspace invite instead.",
        )
    ws, _member = _require_role(db, workspace_id, user, {"owner"})
    target = db.scalar(select(User).where(User.email == payload.email.strip().lower()))
    if target is None or (target.status or "active") != "active":
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Could not add that user to the workspace. Send an invite instead.",
        )
    existing = _membership(db, ws.id, target.id)
    if existing is not None:
        if target.id == ws.owner_id:
            raise HTTPException(status_code=409, detail="The workspace owner is already a member.")
        existing.role = payload.role
        db.commit()
        invalidate_retrieval_cache_for_workspace(db, [ws.id])
        return {"member": {"user_id": target.id, "email": target.email, "full_name": target.full_name, "role": payload.role}}
    member = WorkspaceMember(workspace_id=ws.id, user_id=target.id, role=payload.role)
    db.add(member)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="That user is already a workspace member.")
    invalidate_retrieval_cache_for_workspace(db, [ws.id])
    return {"member": {"user_id": target.id, "email": target.email, "full_name": target.full_name, "role": member.role}}


@router.patch("/{workspace_id}/members/{user_id}")
def update_member(
    workspace_id: str,
    user_id: str,
    payload: MemberUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    ws, _member = _require_role(db, workspace_id, user, {"owner"})
    member = _membership(db, ws.id, user_id)
    if member is None:
        raise HTTPException(status_code=404, detail="Workspace member not found.")
    if user_id == ws.owner_id:
        raise HTTPException(status_code=409, detail="The workspace owner role cannot be changed.")
    member.role = payload.role
    db.commit()
    invalidate_retrieval_cache_for_workspace(db, [ws.id])
    target = db.get(User, user_id)
    return {
        "member": {
            "user_id": user_id,
            "email": target.email if target else None,
            "full_name": target.full_name if target else None,
            "role": member.role,
        }
    }


@router.delete("/{workspace_id}/members/{user_id}")
def remove_member(
    workspace_id: str,
    user_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    ws = _get_workspace(db, workspace_id)
    member = _membership(db, ws.id, user.id)
    if member is None:
        raise HTTPException(status_code=404, detail="Workspace not found.")
    if ws.owner_id == user_id:
        raise HTTPException(status_code=409, detail="The workspace owner cannot be removed.")
    is_owner = ws.owner_id == user.id
    if not is_owner and user_id != user.id:
        raise HTTPException(status_code=403, detail="Only the workspace owner can remove members.")
    if ws.is_suspended and user_id != user.id:
        raise HTTPException(status_code=403, detail="This workspace is suspended.")
    target = _membership(db, ws.id, user_id)
    if target is None:
        raise HTTPException(status_code=404, detail="Workspace member not found.")
    affected = workspace_member_user_ids(db, [ws.id])
    now = utcnow()
    db.execute(
        update(Document)
        .where(Document.workspace_id == ws.id, Document.user_id == user_id)
        .values(workspace_id=None, updated_at=now)
    )
    target_user = db.get(User, user_id)
    if target_user is not None and target_user.email:
        db.execute(
            sa_delete(WorkspaceInvite).where(
                WorkspaceInvite.workspace_id == ws.id,
                WorkspaceInvite.email == target_user.email.lower(),
                WorkspaceInvite.accepted_at.is_(None),
            )
        )
    db.delete(target)
    db.commit()
    invalidate_retrieval_cache_for_users(affected)
    return {"ok": True}


@router.post("/{workspace_id}/invites", status_code=status.HTTP_201_CREATED)
def create_invite(
    workspace_id: str,
    payload: InviteCreate,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    enforce_rate_limit(request, "workspace:invite", 30, 3600, suffix=user.id)
    ws, _member = _require_role(db, workspace_id, user, {"owner"})
    email = payload.email.strip().lower()
    if "@" not in email:
        raise HTTPException(status_code=422, detail="Enter a valid email address.")
    existing_user = db.scalar(select(User).where(User.email == email))
    if existing_user is not None and _membership(db, ws.id, existing_user.id) is not None:
        raise HTTPException(status_code=409, detail="That user is already a workspace member.")
    token = generate_token(32)
    invite = WorkspaceInvite(
        workspace_id=ws.id,
        email=email,
        role=payload.role,
        token_hash=hash_token(token),
        invited_by=user.id,
        expires_at=utcnow() + timedelta(days=payload.expires_in_days),
    )
    db.add(invite)
    db.commit()
    db.refresh(invite)
    return {"invite": _invite_out(invite), "token": token}


@router.delete("/{workspace_id}/invites/{invite_id}")
def revoke_invite(
    workspace_id: str,
    invite_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    ws, _member = _require_role(db, workspace_id, user, {"owner"})
    invite = db.get(WorkspaceInvite, invite_id)
    if invite is None or invite.workspace_id != ws.id:
        raise HTTPException(status_code=404, detail="Workspace invite not found.")
    db.delete(invite)
    db.commit()
    return {"ok": True}


@router.post("/{workspace_id}/documents/{document_id}")
def attach_document(
    workspace_id: str,
    document_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    ws, _member = _require_role(db, workspace_id, user, {"owner", "editor"})

    def _attach() -> dict[str, Any]:
        doc = db.get(Document, document_id)
        if doc is None or doc.user_id != user.id:
            raise HTTPException(status_code=404, detail="Document not found.")
        if doc.workspace_id == ws.id:
            return {"ok": True, "workspace_id": ws.id, "document_id": doc.id}
        if doc.workspace_id is not None and doc.workspace_id != ws.id:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This document is already attached to another workspace. Detach it first.",
            )
        locked_ws = db.scalar(
            select(Workspace).where(Workspace.id == ws.id).with_for_update()
        )
        if locked_ws is None:
            raise HTTPException(status_code=404, detail="Workspace not found.")
        if locked_ws.is_suspended:
            raise HTTPException(status_code=403, detail="This workspace is suspended.")
        quota = int(locked_ws.storage_quota_bytes or 0)
        if quota > 0:
            used = int(
                db.scalar(
                    select(func.coalesce(func.sum(Document.size_bytes), 0)).where(
                        Document.workspace_id == ws.id
                    )
                )
                or 0
            )
            if used + int(doc.size_bytes or 0) > quota:
                raise HTTPException(
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail="Attaching this document would exceed the workspace storage quota.",
                )
        doc.workspace_id = ws.id
        doc.updated_at = utcnow()
        db.commit()
        invalidate_retrieval_cache_for_workspace(db, [ws.id])
        return {"ok": True, "workspace_id": ws.id, "document_id": doc.id}

    if db.get_bind().dialect.name == "sqlite":
        with _sqlite_upload_lock:
            return _attach()
    return _attach()


@router.delete("/{workspace_id}/documents/{document_id}")
def detach_document(
    workspace_id: str,
    document_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    ws, _member = _require_member(db, workspace_id, user)
    doc = db.get(Document, document_id)
    if doc is None or doc.workspace_id != ws.id:
        raise HTTPException(status_code=404, detail="Document not found in this workspace.")
    if doc.user_id != user.id and ws.owner_id != user.id:
        raise HTTPException(status_code=403, detail="You cannot detach another member's document.")
    doc.workspace_id = None
    doc.updated_at = utcnow()
    db.commit()
    invalidate_retrieval_cache_for_workspace(db, [ws.id])
    return {"ok": True}
