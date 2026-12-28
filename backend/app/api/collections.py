from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_user
from app.core.db import get_db
from app.models import Collection, Conversation as ConversationModel, Document, User
from app.schemas import CollectionCreate, CollectionUpdate
from app.serializers import collection_out, document_out

router = APIRouter(prefix="/collections", tags=["collections"])


def _get_collection(db: Session, user_id: str, collection_id: str) -> Collection:
    collection = db.get(Collection, collection_id)
    if collection is None or collection.user_id != user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Collection not found.")
    return collection


def _validate_parent(db: Session, user_id: str, parent_id: str | None, *, self_id: str | None = None) -> str | None:
    cleaned = (parent_id or "").strip() or None
    if not cleaned:
        return None
    if self_id and cleaned == self_id:
        raise HTTPException(status_code=422, detail="A collection can't be its own parent.")
    parent = db.get(Collection, cleaned)
    if parent is None or parent.user_id != user_id:
        raise HTTPException(status_code=404, detail="Parent collection not found.")
    if self_id:
        parent_map = dict(
            db.execute(
                select(Collection.id, Collection.parent_id).where(Collection.user_id == user_id)
            ).all()
        )
        cursor: str | None = cleaned
        seen: set[str] = set()
        while cursor:
            if cursor == self_id:
                raise HTTPException(status_code=422, detail="A collection can't be moved under itself.")
            if cursor in seen:
                raise HTTPException(status_code=422, detail="That parent collection creates a cycle.")
            seen.add(cursor)
            if cursor not in parent_map:
                break
            cursor = parent_map[cursor]
    return cleaned


def _ensure_unique_name(db: Session, user_id: str, name: str, *, exclude_id: str | None = None) -> None:
    stmt = select(Collection.id).where(Collection.user_id == user_id, func.lower(Collection.name) == name.lower())
    if exclude_id:
        stmt = stmt.where(Collection.id != exclude_id)
    if db.scalar(stmt) is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"You already have a collection named “{name}”.",
        )


@router.get("")
def list_collections(db: Session = Depends(get_db), user: User = Depends(get_current_user)) -> dict[str, Any]:
    ready = Document.status == "ready"
    rows = db.execute(
        select(
            Collection,
            func.count(Document.id).label("doc_count"),
            func.coalesce(func.sum(case((ready, 1), else_=0)), 0).label("ready_count"),
            func.coalesce(func.sum(case((ready, Document.page_count), else_=0)), 0).label("pages"),
        )
        .outerjoin(Document, Document.collection_id == Collection.id)
        .where(Collection.user_id == user.id)
        .group_by(Collection.id)
        .order_by(Collection.created_at.asc())
    ).all()
    items = [
        collection_out(c, document_count=doc_count, ready_count=ready_count, page_count=pages)
        for c, doc_count, ready_count, pages in rows
    ]
    return {"items": items}


@router.post("", status_code=status.HTTP_201_CREATED)
def create_collection(
    payload: CollectionCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    if not payload.name:
        raise HTTPException(status_code=422, detail="Collection name cannot be empty.")
    _ensure_unique_name(db, user.id, payload.name)
    parent_id = _validate_parent(db, user.id, payload.parent_id)
    collection = Collection(
        user_id=user.id,
        name=payload.name,
        color=payload.color.upper(),
        icon=payload.icon or "folder",
        parent_id=parent_id,
        is_smart=payload.is_smart,
        smart_rules_json=payload.smart_rules_json,
    )
    db.add(collection)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"You already have a collection named “{payload.name}”.",
        )
    db.refresh(collection)
    from app.services.events import publish_event

    publish_event(user.id, "collection.updated", {"action": "created", "collection_id": collection.id, "name": collection.name})
    return {"collection": collection_out(collection)}


@router.get("/{collection_id}")
def get_collection(
    collection_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    collection = _get_collection(db, user.id, collection_id)
    docs = db.scalars(
        select(Document)
        .where(Document.user_id == user.id, Document.collection_id == collection.id)
        .order_by(Document.created_at.desc())
    ).all()
    ready_docs = [d for d in docs if d.status == "ready"]
    return {
        "collection": collection_out(
            collection,
            document_count=len(docs),
            ready_count=len(ready_docs),
            page_count=sum((d.page_count or 0) for d in ready_docs),
        ),
        "documents": [document_out(d, collection_name=collection.name) for d in docs],
    }


@router.patch("/{collection_id}")
def update_collection(
    collection_id: str,
    payload: CollectionUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    collection = _get_collection(db, user.id, collection_id)
    fields = payload.model_fields_set
    if payload.name is not None and "name" in fields:
        if not payload.name:
            raise HTTPException(status_code=422, detail="Collection name cannot be empty.")
        _ensure_unique_name(db, user.id, payload.name, exclude_id=collection.id)
        collection.name = payload.name
    if payload.color is not None and "color" in fields:
        collection.color = payload.color.upper()
    if payload.icon is not None and "icon" in fields:
        collection.icon = payload.icon or "folder"
    if "parent_id" in fields:
        collection.parent_id = _validate_parent(db, user.id, payload.parent_id, self_id=collection.id)
    if "is_smart" in fields and payload.is_smart is not None:
        collection.is_smart = payload.is_smart
    if "smart_rules_json" in fields:
        collection.smart_rules_json = payload.smart_rules_json
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"You already have a collection named “{collection.name}”.",
        )
    db.refresh(collection)
    counts = db.execute(
        select(
            func.count(Document.id),
            func.coalesce(func.sum(case((Document.status == "ready", 1), else_=0)), 0),
            func.coalesce(func.sum(case((Document.status == "ready", Document.page_count), else_=0)), 0),
        ).where(Document.collection_id == collection.id)
    ).one()
    return {
        "collection": collection_out(
            collection, document_count=counts[0], ready_count=counts[1], page_count=counts[2]
        )
    }


@router.delete("/{collection_id}")
def delete_collection(
    collection_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    collection = _get_collection(db, user.id, collection_id)
    db.execute(
        update(Document)
        .where(Document.user_id == user.id, Document.collection_id == collection.id)
        .values(collection_id=None)
    )
    db.execute(
        update(ConversationModel)
        .where(ConversationModel.user_id == user.id, ConversationModel.collection_id == collection.id)
        .values(collection_id=None)
    )
    db.delete(collection)
    db.commit()
    from app.services.events import publish_event

    publish_event(user.id, "collection.updated", {"action": "deleted", "collection_id": collection_id})
    return {"ok": True}
