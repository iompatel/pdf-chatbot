from __future__ import annotations

import csv
import io
from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, load_only

from app.api.deps import enforce_rate_limit, get_current_user
from app.core.db import get_db
from app.models import (
    Document,
    DocumentChunk,
    Flashcard,
    FlashcardDeck,
    QuizAttempt,
    SavedNote,
    User,
    utcnow,
)
from app.serializers import iso
from app.services.access import accessible_documents_clause
from app.services.quiz_generator import build_result
from app.services.sm2 import schedule_sm2
from app.services.text import truncate

router = APIRouter(prefix="/flashcards", tags=["flashcards"])


def _require_non_blank(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Field cannot be blank.")
    return cleaned


class DeckCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    document_id: str | None = None

    _strip_title = field_validator("title")(_require_non_blank)


class DeckUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)

    _strip_title = field_validator("title")(_require_non_blank)


class CardCreate(BaseModel):
    front: str = Field(min_length=1, max_length=2000)
    back: str = Field(min_length=1, max_length=8000)
    document_id: str | None = None
    page_number: int | None = Field(default=None, ge=1)
    snippet: str | None = Field(default=None, max_length=4000)

    _strip_fields = field_validator("front", "back")(_require_non_blank)


class CardUpdate(BaseModel):
    front: str | None = Field(default=None, min_length=1, max_length=2000)
    back: str | None = Field(default=None, min_length=1, max_length=8000)

    _strip_fields = field_validator("front", "back")(_require_non_blank)


class CardReview(BaseModel):
    quality: int = Field(ge=0, le=5)


class GenerateCardsRequest(BaseModel):
    source: Literal["document", "saved_note", "quiz_mistakes"]
    source_id: str
    limit: int = Field(default=12, ge=1, le=40)


def _deck_payload(deck: FlashcardDeck, *, total: int, due: int) -> dict[str, Any]:
    return {
        "id": deck.id,
        "title": deck.title,
        "description": deck.description,
        "document_id": deck.document_id,
        "card_count": total,
        "due_count": due,
        "created_at": iso(deck.created_at),
        "updated_at": iso(deck.updated_at),
    }


def _deck_out(db: Session, deck: FlashcardDeck) -> dict[str, Any]:
    now = utcnow()
    due_expr = or_(Flashcard.next_review_at.is_(None), Flashcard.next_review_at <= now)
    row = db.execute(
        select(
            func.count(Flashcard.id),
            func.coalesce(func.sum(case((due_expr, 1), else_=0)), 0),
        ).where(Flashcard.deck_id == deck.id)
    ).one()
    return _deck_payload(deck, total=int(row[0] or 0), due=int(row[1] or 0))


def _card_out(card: Flashcard) -> dict[str, Any]:
    now = utcnow()
    due = card.next_review_at is None or card.next_review_at <= now
    return {
        "id": card.id,
        "deck_id": card.deck_id,
        "front": card.front,
        "back": card.back,
        "document_id": card.document_id,
        "page_number": card.page_number,
        "snippet": card.snippet,
        "interval_days": card.interval_days,
        "ease_factor": card.ease_factor,
        "repetitions": card.repetitions,
        "next_review_at": iso(card.next_review_at),
        "last_reviewed_at": iso(card.last_reviewed_at),
        "due": due,
        "created_at": iso(card.created_at),
        "updated_at": iso(card.updated_at),
    }


def _get_deck(db: Session, user_id: str, deck_id: str) -> FlashcardDeck:
    deck = db.get(FlashcardDeck, deck_id)
    if deck is None or deck.user_id != user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Flashcard deck not found.")
    return deck


def _get_card(db: Session, user_id: str, card_id: str) -> Flashcard:
    card = db.get(Flashcard, card_id)
    if card is None or card.user_id != user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Flashcard not found.")
    return card


def _get_accessible_doc(db: Session, user_id: str, document_id: str) -> Document:
    doc = db.scalar(
        select(Document).where(Document.id == document_id, accessible_documents_clause(user_id))
    )
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    return doc


@router.get("/decks")
def list_decks(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    decks = db.scalars(
        select(FlashcardDeck)
        .where(FlashcardDeck.user_id == user.id)
        .order_by(FlashcardDeck.updated_at.desc(), FlashcardDeck.id.desc())
    ).all()
    ids = [deck.id for deck in decks]
    if not ids:
        return {"decks": []}
    now = utcnow()
    due_expr = or_(Flashcard.next_review_at.is_(None), Flashcard.next_review_at <= now)
    stat_rows = db.execute(
        select(
            Flashcard.deck_id,
            func.count(Flashcard.id),
            func.coalesce(func.sum(case((due_expr, 1), else_=0)), 0),
        )
        .where(Flashcard.deck_id.in_(ids))
        .group_by(Flashcard.deck_id)
    ).all()
    stats = {deck_id: (int(total or 0), int(due or 0)) for deck_id, total, due in stat_rows}
    return {
        "decks": [
            _deck_payload(deck, total=stats.get(deck.id, (0, 0))[0], due=stats.get(deck.id, (0, 0))[1])
            for deck in decks
        ]
    }


@router.post("/decks", status_code=status.HTTP_201_CREATED)
def create_deck(
    payload: DeckCreate, db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    if payload.document_id:
        _get_accessible_doc(db, user.id, payload.document_id)
    deck = FlashcardDeck(
        user_id=user.id,
        title=payload.title.strip()[:200],
        description=(payload.description or "").strip() or None,
        document_id=payload.document_id,
    )
    db.add(deck)
    db.commit()
    db.refresh(deck)
    from app.services.events import publish_event

    publish_event(user.id, "flashcard.updated", {"action": "created", "deck_id": deck.id, "title": deck.title})
    return {"deck": _deck_payload(deck, total=0, due=0)}


@router.patch("/decks/{deck_id}")
def update_deck(
    deck_id: str,
    payload: DeckUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    deck = _get_deck(db, user.id, deck_id)
    fields = payload.model_fields_set
    if "title" in fields and payload.title:
        deck.title = payload.title.strip()[:200]
    if "description" in fields:
        deck.description = (payload.description or "").strip() or None
    deck.updated_at = utcnow()
    db.commit()
    db.refresh(deck)
    return {"deck": _deck_out(db, deck)}


@router.delete("/decks/{deck_id}")
def delete_deck(
    deck_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    deck = _get_deck(db, user.id, deck_id)
    db.delete(deck)
    db.commit()
    from app.services.events import publish_event

    publish_event(user.id, "flashcard.updated", {"action": "deleted", "deck_id": deck_id})
    return {"ok": True}


def _existing_fronts(db: Session, deck_id: str) -> set[str]:
    rows = db.scalars(select(Flashcard.front).where(Flashcard.deck_id == deck_id)).all()
    return {str(r or "").strip().lower() for r in rows}


@router.post("/decks/{deck_id}/generate", status_code=status.HTTP_201_CREATED)
def generate_cards(
    deck_id: str,
    payload: GenerateCardsRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    enforce_rate_limit(request, "flashcards:generate", 40, 3600, suffix=user.id)
    deck = _get_deck(db, user.id, deck_id)
    drafts: list[dict[str, Any]] = []

    if payload.source == "document":
        doc = _get_accessible_doc(db, user.id, payload.source_id)
        chunks = list(
            db.scalars(
                select(DocumentChunk)
                .options(
                    load_only(
                        DocumentChunk.id,
                        DocumentChunk.document_id,
                        DocumentChunk.chunk_index,
                        DocumentChunk.page_number,
                        DocumentChunk.section_title,
                        DocumentChunk.content,
                    )
                )
                .where(DocumentChunk.document_id == doc.id)
                .order_by(DocumentChunk.chunk_index.asc())
                .limit(max(payload.limit * 5, 100))
            ).all()
        )
        for chunk in chunks:
            if len(drafts) >= payload.limit:
                break
            content = " ".join((chunk.content or "").split())
            if len(content) < 20:
                continue
            section = (chunk.section_title or "").strip()
            front = (
                f"What does {doc.title} say about {section}?"
                if section
                else f"What does page {chunk.page_number} of {doc.title} cover?"
            )
            drafts.append(
                {
                    "front": front,
                    "back": truncate(content, 600),
                    "document_id": doc.id,
                    "page_number": chunk.page_number,
                    "snippet": truncate(content, 400),
                }
            )
    elif payload.source == "saved_note":
        note = db.get(SavedNote, payload.source_id)
        if note is None or note.user_id != user.id:
            raise HTTPException(status_code=404, detail="Saved note not found.")
        content = (note.content or "").strip()
        if not content:
            raise HTTPException(status_code=422, detail="This note has no content to generate cards from.")
        drafts.append(
            {
                "front": (note.title or "Saved note")[:300],
                "back": truncate(content, 2000),
                "snippet": truncate(content, 400),
            }
        )
        paragraphs = [" ".join(p.split()) for p in content.split("\n\n") if len(" ".join(p.split())) >= 40]
        if len(paragraphs) > 1:
            for idx, para in enumerate(paragraphs[1:], start=2):
                if len(drafts) >= payload.limit:
                    break
                drafts.append(
                    {
                        "front": f"{note.title or 'Note'} — key point {idx}",
                        "back": truncate(para, 1500),
                        "snippet": truncate(para, 400),
                    }
                )
    else:
        attempt = db.get(QuizAttempt, payload.source_id)
        if attempt is None or attempt.user_id != user.id:
            raise HTTPException(status_code=404, detail="Quiz attempt not found.")
        if attempt.status != "completed":
            raise HTTPException(status_code=409, detail="Only completed quizzes can seed flashcards.")
        cfg = attempt.config if isinstance(attempt.config, dict) else {}
        source_docs = cfg.get("source_documents") if isinstance(cfg.get("source_documents"), list) else []
        doc_id_by_title: dict[str, str] = {}
        candidate_doc_ids: list[str] = []
        for entry in source_docs:
            if not isinstance(entry, dict):
                continue
            doc_id = str(entry.get("id") or "").strip()
            title = str(entry.get("title") or "").strip()
            if doc_id:
                candidate_doc_ids.append(doc_id)
                if title:
                    doc_id_by_title.setdefault(title.lower(), doc_id)
        if not candidate_doc_ids and isinstance(cfg.get("selected_pdf_ids"), list):
            candidate_doc_ids = [str(did).strip() for did in cfg["selected_pdf_ids"] if str(did).strip()]
        valid_doc_ids: set[str] = set()
        if candidate_doc_ids:
            for row in db.execute(
                select(Document.id, Document.title, Document.original_name).where(
                    Document.id.in_(candidate_doc_ids),
                    accessible_documents_clause(user.id),
                )
            ).all():
                valid_doc_ids.add(row.id)
                if row.title:
                    doc_id_by_title.setdefault(row.title.strip().lower(), row.id)
                if row.original_name:
                    doc_id_by_title.setdefault(row.original_name.strip().lower(), row.id)
        result = build_result(attempt.id, attempt.questions or [], attempt.answers or {}, 0)
        for detail in result.get("questions_details", []):
            if detail.get("is_correct"):
                continue
            if len(drafts) >= payload.limit:
                break
            correct = detail.get("correct_answer")
            explanation = detail.get("explanation") or ""
            back = f"Correct answer: {correct}"
            if explanation:
                back += f"\n\n{explanation}"
            source_title = str(detail.get("source_document") or "").strip().lower()
            resolved_doc_id = doc_id_by_title.get(source_title) if source_title else None
            if resolved_doc_id not in valid_doc_ids:
                resolved_doc_id = next(iter(valid_doc_ids)) if len(valid_doc_ids) == 1 else None
            drafts.append(
                {
                    "front": detail.get("question") or "Quiz question",
                    "back": back,
                    "document_id": resolved_doc_id,
                    "snippet": truncate(explanation or str(correct or ""), 400),
                    "page_number": detail.get("source_page") if isinstance(detail.get("source_page"), int) else None,
                }
            )
        if not drafts:
            raise HTTPException(status_code=422, detail="No incorrect answers found in this quiz attempt.")

    existing = _existing_fronts(db, deck.id)
    created = 0
    now = utcnow()
    for draft in drafts:
        front_key = draft["front"].strip().lower()
        if not front_key or front_key in existing:
            continue
        existing.add(front_key)
        db.add(
            Flashcard(
                deck_id=deck.id,
                user_id=user.id,
                front=draft["front"][:2000],
                back=draft["back"][:8000],
                document_id=draft.get("document_id"),
                page_number=draft.get("page_number"),
                snippet=draft.get("snippet"),
                next_review_at=now,
            )
        )
        created += 1
    deck.updated_at = now
    db.commit()
    return {"deck": _deck_out(db, deck), "created": created}


@router.get("/decks/{deck_id}/cards")
def list_cards(
    deck_id: str,
    due: bool = Query(default=False),
    limit: int = Query(default=200, ge=1, le=500),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    deck = _get_deck(db, user.id, deck_id)
    stmt = select(Flashcard).where(Flashcard.deck_id == deck.id, Flashcard.user_id == user.id)
    if due:
        now = utcnow()
        stmt = stmt.where(or_(Flashcard.next_review_at.is_(None), Flashcard.next_review_at <= now))
    cards = db.scalars(
        stmt.order_by(Flashcard.next_review_at.asc().nullsfirst(), Flashcard.created_at.asc()).limit(limit)
    ).all()
    return {"deck": _deck_out(db, deck), "cards": [_card_out(c) for c in cards]}


@router.post("/decks/{deck_id}/cards", status_code=status.HTTP_201_CREATED)
def create_card(
    deck_id: str,
    payload: CardCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    deck = _get_deck(db, user.id, deck_id)
    if payload.document_id:
        _get_accessible_doc(db, user.id, payload.document_id)
    now = utcnow()
    card = Flashcard(
        deck_id=deck.id,
        user_id=user.id,
        front=payload.front.strip()[:2000],
        back=payload.back.strip()[:8000],
        document_id=payload.document_id,
        page_number=payload.page_number,
        snippet=payload.snippet,
        next_review_at=now,
    )
    db.add(card)
    deck.updated_at = now
    db.commit()
    db.refresh(card)
    return {"card": _card_out(card)}


@router.patch("/cards/{card_id}")
def update_card(
    card_id: str,
    payload: CardUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    card = _get_card(db, user.id, card_id)
    fields = payload.model_fields_set
    if "front" in fields and payload.front:
        card.front = payload.front.strip()[:2000]
    if "back" in fields and payload.back:
        card.back = payload.back.strip()[:8000]
    card.updated_at = utcnow()
    db.commit()
    db.refresh(card)
    return {"card": _card_out(card)}


@router.delete("/cards/{card_id}")
def delete_card(
    card_id: str, db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    card = _get_card(db, user.id, card_id)
    deck = db.get(FlashcardDeck, card.deck_id)
    db.delete(card)
    if deck is not None:
        deck.updated_at = utcnow()
    db.commit()
    return {"ok": True}


@router.post("/cards/{card_id}/review")
def review_card(
    card_id: str,
    payload: CardReview,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    card = _get_card(db, user.id, card_id)
    now = utcnow()
    result = schedule_sm2(
        quality=payload.quality,
        repetitions=card.repetitions,
        interval_days=card.interval_days,
        ease_factor=card.ease_factor,
        now=now,
    )
    card.interval_days = result.interval_days
    card.ease_factor = result.ease_factor
    card.repetitions = result.repetitions
    card.next_review_at = result.next_review_at
    card.last_reviewed_at = now
    card.updated_at = now
    db.commit()
    db.refresh(card)
    return {"card": _card_out(card)}


@router.get("/due")
def due_cards(
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    now = utcnow()
    cards = db.scalars(
        select(Flashcard)
        .join(FlashcardDeck, FlashcardDeck.id == Flashcard.deck_id)
        .where(
            Flashcard.user_id == user.id,
            FlashcardDeck.user_id == user.id,
            or_(Flashcard.next_review_at.is_(None), Flashcard.next_review_at <= now),
        )
        .order_by(Flashcard.next_review_at.asc().nullsfirst())
        .limit(limit)
    ).all()
    return {"cards": [_card_out(c) for c in cards]}


@router.get("/stats")
def flashcard_stats(
    db: Session = Depends(get_db), user: User = Depends(get_current_user)
) -> dict[str, Any]:
    now = utcnow()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_ago = now - timedelta(days=7)
    due_expr = or_(Flashcard.next_review_at.is_(None), Flashcard.next_review_at <= now)
    row = db.execute(
        select(
            func.count(Flashcard.id),
            func.coalesce(func.sum(case((due_expr, 1), else_=0)), 0),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (Flashcard.last_reviewed_at.is_not(None))
                            & (Flashcard.last_reviewed_at >= today_start),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(
                func.sum(
                    case(
                        (
                            (Flashcard.last_reviewed_at.is_not(None))
                            & (Flashcard.last_reviewed_at >= week_ago),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ),
            func.coalesce(func.sum(case((Flashcard.interval_days >= 21, 1), else_=0)), 0),
            func.avg(Flashcard.ease_factor),
        ).where(Flashcard.user_id == user.id)
    ).one()
    return {
        "total_cards": int(row[0] or 0),
        "due_cards": int(row[1] or 0),
        "reviewed_today": int(row[2] or 0),
        "reviews_this_week": int(row[3] or 0),
        "mature_cards": int(row[4] or 0),
        "average_ease": round(float(row[5] or 0.0), 3),
    }


@router.get("/decks/{deck_id}/export")
def export_deck(
    deck_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    deck = _get_deck(db, user.id, deck_id)
    cards = db.scalars(
        select(Flashcard).where(Flashcard.deck_id == deck.id).order_by(Flashcard.created_at.asc())
    ).all()
    from app.services.export import sanitize_csv_cell

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Front", "Back"])
    for card in cards:
        back = card.back
        if card.page_number:
            back = f"{back}\n\nSource page: {card.page_number}"
        writer.writerow([sanitize_csv_cell(card.front), sanitize_csv_cell(back)])
    safe = "".join(ch if ch.isalnum() or ch in "-_ " else "" for ch in deck.title).strip().replace(" ", "-").lower()[:48] or "flashcards"
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{safe}-anki.csv"',
            "Cache-Control": "no-store",
        },
    )
