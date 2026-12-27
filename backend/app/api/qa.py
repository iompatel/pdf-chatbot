"""All Q&A bank endpoints backed by the existing document chunks and quiz generator."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, load_only, selectinload

from app.api.deps import enforce_rate_limit, get_current_user
from app.core.db import get_db
from app.core.sql_utils import like_pattern
from app.models import Document, DocumentChunk, QABank, QAItem, QuizAttempt, User, utcnow
from app.serializers import iso
from app.services.access import accessible_documents_clause
from app.services.limits import enforce_daily_limit, refund_daily_limit
from app.services.quiz_generator import SourceChunk, generate_quiz, public_question

router = APIRouter(prefix="/qa", tags=["qa"])


class QAGenerateRequest(BaseModel):
    document_ids: list[str] = Field(default_factory=list, max_length=50)
    style: Literal["detailed", "short", "flashcards"] = "detailed"
    max_items: int = Field(default=40, ge=1, le=50)


class QAItemUpdate(BaseModel):
    bookmarked: bool


class QAExportRequest(BaseModel):
    format: Literal["md", "pdf"] = "md"


def _item_out(item: QAItem) -> dict[str, Any]:
    return {
        "id": item.id,
        "bank_id": item.bank_id,
        "document_id": item.document_id,
        "document_name": item.document_name,
        "page_number": int(item.page_number or 1),
        "section_title": item.section_title,
        "question": item.question,
        "answer": item.answer,
        "quote": item.quote,
        "bookmarked": bool(item.bookmarked),
        "item_order": int(item.item_order or 0),
    }


def _bank_out(bank: QABank, *, include_items: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": bank.id,
        "title": bank.title,
        "document_ids": list(bank.document_ids or []),
        "scope_label": bank.scope_label or "",
        "style": bank.style or "detailed",
        "total_pages": int(bank.total_pages or 0),
        "total_items": int(bank.total_items or 0),
        "is_pinned": bool(bank.is_pinned),
        "created_at": iso(bank.created_at),
    }
    if include_items:
        data["items"] = [_item_out(item) for item in (bank.items or [])]
    return data


def _get_bank(db: Session, user_id: str, bank_id: str) -> QABank:
    bank = db.scalar(
        select(QABank)
        .options(selectinload(QABank.items))
        .where(QABank.id == bank_id, QABank.user_id == user_id)
    )
    if bank is None:
        raise HTTPException(status_code=404, detail="Q&A bank not found.")
    return bank


def _load_chunks(db: Session, user: User, document_ids: list[str]) -> tuple[list[SourceChunk], list[Document]]:
    stmt = select(Document).where(
        accessible_documents_clause(user.id),
        Document.status == "ready",
    )
    if document_ids:
        stmt = stmt.where(Document.id.in_(document_ids))
    docs = list(db.scalars(stmt.order_by(Document.created_at.asc())).all())
    if not docs:
        raise HTTPException(
            status_code=422,
            detail="No ready PDFs found for this selection. Upload and index a PDF first.",
        )
    doc_map = {doc.id: doc for doc in docs}
    max_total_chunks = 500
    per_doc = max(10, max_total_chunks // max(1, len(doc_map)))
    ranked = (
        select(
            DocumentChunk.id.label("cid"),
            func.row_number()
            .over(partition_by=DocumentChunk.document_id, order_by=DocumentChunk.chunk_index.asc())
            .label("rn"),
        )
        .where(DocumentChunk.document_id.in_(doc_map.keys()))
        .subquery()
    )
    rows = db.execute(
        select(DocumentChunk)
        .join(ranked, ranked.c.cid == DocumentChunk.id)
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
        .where(ranked.c.rn <= per_doc)
        .order_by(DocumentChunk.document_id.asc(), DocumentChunk.chunk_index.asc())
        .limit(max_total_chunks)
    ).scalars().all()
    chunks: list[SourceChunk] = []
    for row in rows:
        doc = doc_map.get(row.document_id)
        if doc is None:
            continue
        content = (row.content or "").strip()
        if not content:
            continue
        chunks.append(
            SourceChunk(
                document_id=doc.id,
                document_title=(doc.title or doc.original_name or "Document").strip(),
                page_number=int(row.page_number or 1),
                section_title=row.section_title,
                content=content,
            )
        )
    if not chunks:
        raise HTTPException(status_code=422, detail="The selected PDFs have no indexed text yet.")
    return chunks, docs


@router.get("")
def list_qa_banks(
    search: str | None = Query(default=None, max_length=200),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    stmt = select(QABank).where(QABank.user_id == user.id)
    if search and search.strip():
        needle = like_pattern(search.strip())
        stmt = stmt.where(or_(QABank.title.ilike(needle, escape="\\"), QABank.scope_label.ilike(needle, escape="\\")))
    banks = list(
        db.scalars(stmt.order_by(QABank.is_pinned.desc(), QABank.created_at.desc())).all()
    )
    return {"banks": [_bank_out(bank) for bank in banks]}


@router.get("/{bank_id}")
def get_qa_bank(
    bank_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    bank = _get_bank(db, user.id, bank_id)
    return {"bank": _bank_out(bank, include_items=True)}


@router.post("/generate", status_code=status.HTTP_201_CREATED)
def generate_qa_bank(
    payload: QAGenerateRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    enforce_rate_limit(request, "qa:generate", 20, 3600, suffix=user.id)
    chunks, docs = _load_chunks(db, user, list(dict.fromkeys(payload.document_ids)))
    enforce_daily_limit(db, user, "quiz")
    try:
        questions = generate_quiz(
            chunks,
            question_count=min(50, max(1, payload.max_items)),
            difficulty="mixed",
            question_type="short_answer",
        )
    except Exception:
        refund_daily_limit(db, user.id, "quiz")
        raise
    if not questions:
        refund_daily_limit(db, user.id, "quiz")
        raise HTTPException(
            status_code=422,
            detail="Could not extract Q&As from this selection. Try a document with more text.",
        )
    titles = [((doc.title or doc.original_name or "Document").strip()) for doc in docs]
    title = " + ".join(titles[:2])
    if len(titles) > 2:
        title += f" + {len(titles) - 2} more"
    title = (title or "All Q&A")[:280] + " — Q&A"
    scope_label = "All PDFs" if not payload.document_ids else ", ".join(titles[:3])
    doc_by_title = {((doc.title or doc.original_name or "Document").strip()): doc for doc in docs}
    bank = QABank(
        user_id=user.id,
        title=title[:300],
        document_ids=[doc.id for doc in docs],
        scope_label=scope_label[:300],
        style=payload.style,
        total_pages=sum(int(doc.page_count or 0) for doc in docs),
        total_items=len(questions),
    )
    db.add(bank)
    db.flush()
    for index, question in enumerate(questions):
        source_title = str(question.get("source_document") or "")
        source_doc = doc_by_title.get(source_title)
        answer = str(question.get("answer_text") or "").strip()
        explanation = str(question.get("explanation") or "").strip()
        quote = explanation
        if quote.lower().startswith("source:"):
            quote = quote.split(".", 1)[1].strip() if "." in quote else quote
        if payload.style == "short":
            answer = answer[:160]
            quote = None
        elif payload.style == "flashcards":
            quote = None
        elif explanation:
            answer = f"{answer}\n\n{explanation}" if answer else explanation
        db.add(
            QAItem(
                bank_id=bank.id,
                user_id=user.id,
                document_id=source_doc.id if source_doc is not None else None,
                document_name=source_title or (titles[0] if titles else "Document"),
                page_number=int(question.get("source_page") or 1),
                section_title=question.get("source_section") or None,
                question=str(question.get("question") or "Question"),
                answer=answer or explanation,
                quote=quote or None,
                item_order=index,
            )
        )
    db.commit()
    bank = _get_bank(db, user.id, bank.id)
    return {"bank": _bank_out(bank, include_items=True)}


@router.post("/{bank_id}/quiz", status_code=status.HTTP_201_CREATED)
def create_quiz_from_qa_bank(
    bank_id: str,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Create an interactive quiz directly from the bank's extracted Q&A cards."""
    enforce_rate_limit(request, "qa:quiz", 30, 3600, suffix=user.id)
    bank = _get_bank(db, user.id, bank_id)
    items = list(bank.items or [])
    if not items:
        raise HTTPException(status_code=422, detail="This Q&A bank has no questions yet.")
    questions: list[dict[str, Any]] = []
    for item in items[:30]:
        questions.append(
            {
                "id": item.id,
                "question": item.question,
                "question_type": "short_answer",
                "difficulty": "medium",
                "options": {},
                "correct_answer_index": 0,
                "correct_answer_bool": False,
                "answer_text": item.answer.split("\n\n", 1)[0].strip() or item.answer,
                "explanation": item.quote or f"Source: {item.document_name}, page {item.page_number}.",
                "source_page": item.page_number,
                "source_document": item.document_name,
                "source_section": item.section_title or "",
                "topic": item.section_title or item.document_name or "General",
            }
        )
    source_doc_ids = list(bank.document_ids or [])
    title_by_id: dict[str, str] = {}
    if source_doc_ids:
        for doc_row in db.execute(
            select(Document.id, Document.title, Document.original_name).where(
                Document.id.in_(source_doc_ids),
                accessible_documents_clause(user.id),
            )
        ).all():
            title_by_id[doc_row.id] = (doc_row.title or doc_row.original_name or "Document").strip()
    config = {
        "question_count": len(questions),
        "difficulty": "medium",
        "question_type": "short_answer",
        "include_timer": False,
        "source_scope": "all_pdfs",
        "selected_pdf_ids": source_doc_ids,
        "collection_id": None,
        "source_documents": [
            {"id": doc_id, "title": title_by_id.get(doc_id) or bank.scope_label or bank.title}
            for doc_id in source_doc_ids
        ],
    }
    enforce_daily_limit(db, user, "quiz")
    started = utcnow()
    attempt = QuizAttempt(
        user_id=user.id,
        title=(bank.title or "Q&A Bank Quiz")[:240],
        config=config,
        questions=questions,
        answers={},
        status="in_progress",
        score=0,
        total=len(questions),
        percentage=0.0,
        started_at=started,
    )
    db.add(attempt)
    db.commit()
    db.refresh(attempt)
    return {
        "quiz_id": attempt.id,
        "title": attempt.title,
        "config": config,
        "questions": [public_question(q) for q in questions],
        "total_questions": len(questions),
        "estimated_time_minutes": max(1, len(questions)),
        "status": attempt.status,
        "started_at": iso(attempt.started_at),
        "completed_at": None,
        "created_at": iso(attempt.started_at),
        "deadline_at": None,
        "saved_answers": {},
        "result": None,
    }


@router.patch("/items/{item_id}")
def update_qa_item(
    item_id: str,
    payload: QAItemUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    item = db.get(QAItem, item_id)
    if item is None or item.user_id != user.id:
        raise HTTPException(status_code=404, detail="Q&A item not found.")
    item.bookmarked = bool(payload.bookmarked)
    db.commit()
    db.refresh(item)
    return {"item": _item_out(item)}


@router.delete("/{bank_id}")
def delete_qa_bank(
    bank_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    bank = _get_bank(db, user.id, bank_id)
    db.delete(bank)
    db.commit()
    return {"ok": True}


@router.post("/{bank_id}/export")
def export_qa_bank(
    bank_id: str,
    payload: QAExportRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    bank = _get_bank(db, user.id, bank_id)
    items = list(bank.items or [])
    safe_name = "".join(ch if ch.isalnum() or ch in "-_ " else "" for ch in bank.title).strip().replace(" ", "-").lower()[:60] or "qa-bank"
    if payload.format == "md":
        lines = [f"# {bank.title}", "", f"Scope: {bank.scope_label}", ""]
        for index, item in enumerate(items, start=1):
            lines.append(f"## Q{index}. {item.question}")
            lines.append("")
            lines.append(item.answer)
            if item.quote:
                lines.append("")
                lines.append(f"> {item.quote}")
            lines.append("")
            lines.append(f"*Source: {item.document_name}, p.{item.page_number}*")
            lines.append("")
        return Response(
            content="\n".join(lines),
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="{safe_name}.md"',
                "Cache-Control": "no-store",
            },
        )

    import io
    from xml.sax.saxutils import escape

    from reportlab.lib.pagesizes import LETTER
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import inch
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=LETTER, leftMargin=0.8 * inch, rightMargin=0.8 * inch, topMargin=0.8 * inch, bottomMargin=0.8 * inch, title=bank.title)
    styles = getSampleStyleSheet()
    story: list[Any] = [Paragraph(escape(bank.title), styles["Title"]), Spacer(1, 10)]
    for index, item in enumerate(items, start=1):
        story.append(Paragraph(escape(f"Q{index}. {item.question}"), styles["Heading3"]))
        story.append(Paragraph(escape(item.answer), styles["BodyText"]))
        if item.quote:
            story.append(Paragraph(escape(f"“{item.quote}”"), styles["Italic"]))
        story.append(Paragraph(escape(f"Source: {item.document_name}, p.{item.page_number}"), styles["BodyText"]))
        story.append(Spacer(1, 8))
    doc.build(story)
    return Response(
        content=buffer.getvalue(),
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="{safe_name}.pdf"',
            "Cache-Control": "no-store",
        },
    )
