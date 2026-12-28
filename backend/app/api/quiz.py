"""Quiz endpoints — generate grounded quizzes from indexed PDF chunks."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, load_only

from app.api.deps import enforce_rate_limit, get_current_user
from app.core.config import get_settings
from app.core.db import get_db
from app.services.access import accessible_documents_clause
from app.models import Document, DocumentChunk, QuizAttempt, User, utcnow
from app.schemas import (
    QuizAttemptOut,
    QuizConfig,
    QuizHistoryItem,
    QuizHistoryResponse,
    QuizProgressRequest,
    QuizResult,
    QuizStats,
    QuizSubmitRequest,
)
from app.services.limits import enforce_daily_limit, refund_daily_limit
from app.services.llm import get_llm
from app.services.webhooks import dispatch_event_async
from app.serializers import iso
from app.services.quiz_generator import (
    SourceChunk,
    build_result,
    generate_quiz,
    public_question,
)

router = APIRouter(prefix="/quiz", tags=["quiz"])

_PASS_THRESHOLD = 70.0
_CONFIG_FIELDS = set(QuizConfig.model_fields.keys())
_MAX_QUIZ_CHUNKS = 600
_MAX_ANSWER_BYTES = 32_768
_MAX_ANSWER_VALUE_CHARS = 2_000


def _validate_answers_payload(raw_answers: dict[str, Any] | None, known_ids: set[str]) -> dict[str, Any]:
    if not raw_answers:
        return {}
    if len(raw_answers) > max(100, len(known_ids) + 20):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Too many answers submitted for this quiz.",
        )
    cleaned: dict[str, Any] = {}
    for qid, value in raw_answers.items():
        if qid not in known_ids:
            continue
        if isinstance(value, str) and len(value) > _MAX_ANSWER_VALUE_CHARS:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="An answer exceeds the maximum allowed length.",
            )
        if not isinstance(value, (str, int, float, bool, type(None))):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Unsupported answer format.",
            )
        cleaned[qid] = value
    try:
        encoded = json.dumps(cleaned, allow_nan=False)
    except (TypeError, ValueError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid answer payload.",
        )
    if len(encoded.encode("utf-8")) > _MAX_ANSWER_BYTES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Answer payload is too large.",
        )
    return cleaned


# --------------------------------------------------------------------------- helpers


def _display_title(doc: Document) -> str:
    title = (doc.title or "").strip()
    if title and title.lower() != "(anonymous)":
        return title
    return (doc.original_name or title or "Document").strip()


def _config_from_stored(stored: dict[str, Any] | None) -> QuizConfig:
    data = {k: v for k, v in (stored or {}).items() if k in _CONFIG_FIELDS}
    try:
        return QuizConfig(**data)
    except Exception:
        return QuizConfig()


def _attempt_title(titles: list[str]) -> str:
    unique: list[str] = []
    for t in titles:
        clean = (t or "").strip()
        if clean and clean not in unique:
            unique.append(clean)
    if not unique:
        return "Quiz"
    title = " + ".join(unique)
    if len(title) > 240:
        title = title[:237].rstrip() + "…"
    return title


def _source_titles(attempt: QuizAttempt) -> list[str]:
    stored = attempt.config or {}
    docs = stored.get("source_documents")
    if isinstance(docs, list):
        titles = [str(d.get("title")) for d in docs if isinstance(d, dict) and d.get("title")]
        if titles:
            return titles
    seen: list[str] = []
    for q in attempt.questions or []:
        name = q.get("source_document")
        if name and name not in seen:
            seen.append(str(name))
    return seen


def _get_attempt(db: Session, user_id: str, attempt_id: str) -> QuizAttempt:
    attempt = db.get(QuizAttempt, attempt_id)
    if attempt is None or attempt.user_id != user_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Quiz attempt not found.")
    return attempt


def _time_taken(attempt: QuizAttempt) -> int:
    if attempt.completed_at is None or attempt.started_at is None:
        return 0
    return max(0, int((attempt.completed_at - attempt.started_at).total_seconds()))


def _result_for(attempt: QuizAttempt) -> QuizResult | None:
    if attempt.status != "completed":
        return None
    result = build_result(
        attempt.id,
        attempt.questions or [],
        attempt.answers or {},
        _time_taken(attempt),
    )
    # Trust the stored aggregate score/percentage if present.
    result["score"] = int(attempt.score or 0)
    result["total"] = int(attempt.total or len(attempt.questions or []))
    result["percentage"] = float(attempt.percentage or 0.0)
    result["passed"] = result["percentage"] >= _PASS_THRESHOLD
    return QuizResult(**result)


def _attempt_out(attempt: QuizAttempt, config: QuizConfig | None = None) -> QuizAttemptOut:
    cfg = config or _config_from_stored(attempt.config)
    questions = attempt.questions or []
    public = [public_question(q) for q in questions]
    return QuizAttemptOut(
        quiz_id=attempt.id,
        title=attempt.title,
        config=cfg,
        questions=public,
        total_questions=len(questions),
        estimated_time_minutes=max(1, len(questions)),
        status=attempt.status,
        started_at=iso(attempt.started_at),
        completed_at=iso(attempt.completed_at),
        created_at=iso(attempt.started_at),
        deadline_at=iso(attempt.deadline_at),
        saved_answers=dict(attempt.answers or {}) if attempt.status != "completed" else {},
        result=_result_for(attempt),
    )


def _resolve_documents(db: Session, user: User, payload: QuizConfig) -> list[Document]:
    """Pick the ready documents a quiz should be generated from."""
    selected_ids: list[str] = []
    for raw in payload.selected_pdf_ids or []:
        if raw and raw not in selected_ids:
            selected_ids.append(raw)

    base = select(Document).where(accessible_documents_clause(user.id), Document.status == "ready")

    if selected_ids:
        docs = list(db.scalars(base.where(Document.id.in_(selected_ids))).all())
        order = {doc_id: idx for idx, doc_id in enumerate(selected_ids)}
        docs.sort(key=lambda d: order.get(d.id, 10**9))
    elif payload.source_scope == "single_pdf":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Select at least one PDF to generate a quiz from.",
        )
    elif payload.source_scope == "collection" and payload.collection_id:
        docs = list(
            db.scalars(
                base.where(Document.collection_id == payload.collection_id).order_by(Document.created_at.asc())
            ).all()
        )
    else:
        docs = list(db.scalars(base.order_by(Document.created_at.asc())).all())

    if not docs:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No ready PDFs found for this selection. Upload and index a PDF first.",
        )
    return docs


def _load_chunks(
    db: Session, user_id: str, docs: list[Document]
) -> tuple[list[SourceChunk], list[dict[str, str]]]:
    doc_ids = [d.id for d in docs]
    title_by_id = {d.id: _display_title(d) for d in docs}
    per_doc = max(20, _MAX_QUIZ_CHUNKS // max(1, len(doc_ids)))
    ranked = (
        select(
            DocumentChunk.id.label("cid"),
            func.row_number()
            .over(partition_by=DocumentChunk.document_id, order_by=DocumentChunk.chunk_index.asc())
            .label("rn"),
        )
        .where(DocumentChunk.document_id.in_(doc_ids))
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
        .limit(_MAX_QUIZ_CHUNKS)
    ).scalars().all()
    by_doc: dict[str, list[DocumentChunk]] = {doc_id: [] for doc_id in doc_ids}
    for row in rows:
        by_doc.setdefault(row.document_id, []).append(row)

    chunks: list[SourceChunk] = []
    for doc in docs:
        title = title_by_id[doc.id]
        for row in by_doc.get(doc.id, []):
            content = (row.content or "").strip()
            if not content:
                continue
            chunks.append(
                SourceChunk(
                    document_id=doc.id,
                    document_title=title,
                    page_number=int(row.page_number or 1),
                    section_title=row.section_title,
                    content=content,
                )
            )
    sources = [{"id": d.id, "title": title_by_id[d.id]} for d in docs]
    return chunks, sources


# --------------------------------------------------------------------------- endpoints


@router.get("/config", response_model=QuizConfig)
def quiz_config_default() -> QuizConfig:
    """Default quiz configuration for the client."""
    return QuizConfig()


@router.post("/generate", response_model=QuizAttemptOut, status_code=status.HTTP_201_CREATED)
def generate_quiz_endpoint(
    payload: QuizConfig,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> QuizAttemptOut:
    """Generate a quiz from the user's indexed PDFs and persist the attempt."""
    enforce_rate_limit(request, "quiz:generate", 30, 3600, suffix=user.id)

    docs = _resolve_documents(db, user, payload)
    chunks, sources = _load_chunks(db, user.id, docs)
    if not chunks:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="The selected PDFs have no indexed text yet. Wait for indexing to finish and try again.",
        )

    enforce_daily_limit(db, user, "quiz")
    settings = get_settings()
    llm = get_llm() if settings.llm_enabled else None
    try:
        questions = generate_quiz(
            chunks,
            question_count=payload.question_count,
            difficulty=payload.difficulty,
            question_type=payload.question_type,
            llm=llm,
            llm_question_count=max(1, payload.question_count // 3) if llm else 0,
        )
    except Exception:
        refund_daily_limit(db, user.id, "quiz")
        raise
    if not questions:
        refund_daily_limit(db, user.id, "quiz")
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Could not build questions from this selection. "
                "Try a different question type or include more pages."
            ),
        )

    titles = [s["title"] for s in sources]
    stored_config = payload.model_dump()
    stored_config["source_documents"] = sources

    started = utcnow()
    attempt = QuizAttempt(
        user_id=user.id,
        title=_attempt_title(titles),
        config=stored_config,
        questions=questions,
        answers=None,
        status="in_progress",
        score=0,
        total=len(questions),
        percentage=0.0,
        started_at=started,
        deadline_at=(started + timedelta(minutes=max(1, len(questions)))) if payload.include_timer else None,
    )
    db.add(attempt)
    db.commit()
    db.refresh(attempt)
    from app.services.events import publish_event

    publish_event(user.id, "quiz.updated", {"action": "created", "quiz_id": attempt.id, "total": len(questions)})
    return _attempt_out(attempt, config=payload)


@router.get("/history", response_model=QuizHistoryResponse)
def quiz_history(
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> QuizHistoryResponse:
    """Completed quiz attempts, newest first."""
    stmt = select(QuizAttempt).where(
        QuizAttempt.user_id == user.id, QuizAttempt.status == "completed"
    )
    total = int(db.scalar(select(func.count()).select_from(stmt.subquery())) or 0)
    page = list(
        db.scalars(
            stmt.order_by(
                QuizAttempt.completed_at.desc(),
                QuizAttempt.started_at.desc(),
                QuizAttempt.id.desc(),
            )
            .limit(limit)
            .offset(offset)
        ).all()
    )
    items = [
        QuizHistoryItem(
            id=a.id,
            score=int(a.score or 0),
            total=int(a.total or len(a.questions or [])),
            percentage=float(a.percentage or 0.0),
            passed=float(a.percentage or 0.0) >= _PASS_THRESHOLD,
            status=a.status,
            question_count=len(a.questions or []),
            source_titles=_source_titles(a),
            started_at=iso(a.started_at),
            completed_at=iso(a.completed_at),
            time_taken_seconds=_time_taken(a) if a.completed_at else None,
        )
        for a in page
    ]
    return QuizHistoryResponse(items=items, total=total)


@router.get("/stats", response_model=QuizStats)
def quiz_stats(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> QuizStats:
    """Aggregate performance across completed quizzes."""
    row = db.execute(
        select(
            func.count(QuizAttempt.id),
            func.coalesce(func.avg(QuizAttempt.percentage), 0.0),
            func.coalesce(func.max(QuizAttempt.percentage), 0.0),
            func.coalesce(func.sum(func.coalesce(QuizAttempt.total, 0)), 0),
            func.coalesce(func.sum(func.coalesce(QuizAttempt.score, 0)), 0),
        ).where(QuizAttempt.user_id == user.id, QuizAttempt.status == "completed")
    ).one()
    if not row[0]:
        return QuizStats()
    return QuizStats(
        quizzes_taken=int(row[0]),
        average_score=round(float(row[1] or 0.0), 1),
        best_score=round(float(row[2] or 0.0), 1),
        questions_answered=int(row[3] or 0),
        correct_answers=int(row[4] or 0),
    )


@router.patch("/{attempt_id}/progress", response_model=QuizAttemptOut)
def save_quiz_progress(
    attempt_id: str,
    payload: QuizProgressRequest,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> QuizAttemptOut:
    """Persist in-progress answers for resume."""
    attempt = _get_attempt(db, user.id, attempt_id)
    if attempt.status == "completed":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This quiz has already been submitted.")
    now = utcnow()
    if attempt.deadline_at is not None and now > attempt.deadline_at + timedelta(seconds=30):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The timer for this quiz has expired. Start a new quiz to try again.",
        )
    known_ids = {str(q.get("id", "")) for q in (attempt.questions or [])}
    validated = _validate_answers_payload(payload.answers, known_ids)
    merged = dict(attempt.answers or {})
    for qid, value in validated.items():
        if value is None:
            merged.pop(qid, None)
        else:
            merged[qid] = value
    result = db.execute(
        update(QuizAttempt)
        .where(
            QuizAttempt.id == attempt.id,
            QuizAttempt.user_id == user.id,
            QuizAttempt.status == "in_progress",
        )
        .values(answers=merged)
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This quiz has already been submitted.")
    db.commit()
    db.refresh(attempt)
    return _attempt_out(attempt)


@router.post("/weak-areas", response_model=QuizAttemptOut, status_code=status.HTTP_201_CREATED)
def generate_weak_areas_quiz(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> QuizAttemptOut:
    """Build a targeted quiz from topics where recent accuracy is below 70%."""
    enforce_rate_limit(request, "quiz:generate", 30, 3600, suffix=user.id)
    attempts = list(
        db.scalars(
            select(QuizAttempt)
            .where(QuizAttempt.user_id == user.id, QuizAttempt.status == "completed")
            .order_by(QuizAttempt.completed_at.desc())
            .limit(10)
        ).all()
    )
    if not attempts:
        raise HTTPException(status_code=404, detail="Complete at least one quiz before drilling weak areas.")
    topic_stats: dict[str, dict[str, int]] = {}
    for attempt in attempts:
        result = build_result(attempt.id, attempt.questions or [], attempt.answers or {}, 0)
        for stat in result.get("topic_breakdown", []):
            bucket = topic_stats.setdefault(stat["topic"], {"correct": 0, "total": 0})
            bucket["correct"] += int(stat.get("correct", 0))
            bucket["total"] += int(stat.get("total", 0))
    weak_topics = [
        topic
        for topic, stat in topic_stats.items()
        if stat["total"] > 0 and (stat["correct"] / stat["total"]) < 0.7
    ]
    if not weak_topics:
        raise HTTPException(status_code=404, detail="No weak areas found yet — your recent topics are all above 70%.")
    docs = list(
        db.scalars(
            select(Document).where(accessible_documents_clause(user.id), Document.status == "ready")
        ).all()
    )
    if not docs:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No ready PDFs found to drill weak areas.",
        )
    chunks_all, sources = _load_chunks(db, user.id, docs)
    weak_terms = [w.lower() for topic in weak_topics for w in topic.replace("/", " ").split() if len(w) > 2]
    filtered = [
        c
        for c in chunks_all
        if any(term in (c.section_title or "").lower() or term in c.content.lower() for term in weak_terms)
    ]
    if not filtered:
        filtered = chunks_all
    if not filtered:
        raise HTTPException(status_code=422, detail="No indexed content available to drill weak areas.")
    enforce_daily_limit(db, user, "quiz")
    try:
        questions = generate_quiz(filtered, question_count=10, difficulty="medium", question_type="mcq")
    except Exception:
        refund_daily_limit(db, user.id, "quiz")
        raise
    if not questions:
        refund_daily_limit(db, user.id, "quiz")
        raise HTTPException(status_code=422, detail="Could not build questions for your weak areas.")
    started = utcnow()
    config = QuizConfig(question_count=max(5, min(10, len(questions))), source_scope="all_pdfs")
    stored_config = config.model_dump()
    stored_config["source_documents"] = sources
    stored_config["weak_areas"] = weak_topics
    attempt = QuizAttempt(
        user_id=user.id,
        title=_attempt_title(["Weak areas: " + ", ".join(weak_topics[:3])]),
        config=stored_config,
        questions=questions,
        answers=None,
        status="in_progress",
        score=0,
        total=len(questions),
        percentage=0.0,
        started_at=started,
    )
    db.add(attempt)
    db.commit()
    db.refresh(attempt)
    return _attempt_out(attempt, config=config)


@router.get("/study-analytics")
def quiz_study_analytics(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    """Score trendline and topic mastery for the study dashboard."""
    attempts = list(
        db.scalars(
            select(QuizAttempt)
            .where(QuizAttempt.user_id == user.id, QuizAttempt.status == "completed")
            .order_by(QuizAttempt.completed_at.desc(), QuizAttempt.started_at.desc())
            .limit(100)
        ).all()
    )
    attempts.reverse()
    trendline: list[dict[str, Any]] = []
    topic_stats: dict[str, dict[str, int]] = {}
    for attempt in attempts:
        result = build_result(attempt.id, attempt.questions or [], attempt.answers or {}, 0)
        trendline.append(
            {
                "id": attempt.id,
                "title": attempt.title,
                "percentage": float(attempt.percentage or result.get("percentage", 0.0)),
                "score": int(attempt.score or 0),
                "total": int(attempt.total or len(attempt.questions or [])),
                "completed_at": iso(attempt.completed_at),
            }
        )
        for stat in result.get("topic_breakdown", []):
            bucket = topic_stats.setdefault(stat["topic"], {"correct": 0, "total": 0})
            bucket["correct"] += int(stat.get("correct", 0))
            bucket["total"] += int(stat.get("total", 0))
    mastery = [
        {
            "topic": topic,
            "correct": stat["correct"],
            "total": stat["total"],
            "accuracy": round((stat["correct"] / stat["total"]) * 100, 1) if stat["total"] else 0.0,
        }
        for topic, stat in topic_stats.items()
    ]
    mastery.sort(key=lambda item: item["accuracy"])
    dates = sorted({a.completed_at.date() for a in attempts if a.completed_at})
    streak = 0
    if dates:
        cursor = dates[-1]
        today = utcnow().date()
        if (today - cursor).days <= 1:
            streak = 1
            date_set = set(dates)
            walk = cursor - timedelta(days=1)
            while walk in date_set:
                streak += 1
                walk -= timedelta(days=1)
    return {
        "quizzes_taken": len(attempts),
        "trendline": trendline,
        "topic_mastery": mastery,
        "weekly_streak_days": streak,
    }


@router.get("/{attempt_id}", response_model=QuizAttemptOut)
def quiz_attempt_detail(
    attempt_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> QuizAttemptOut:
    """Load an attempt. Completed attempts include the graded result."""
    attempt = _get_attempt(db, user.id, attempt_id)
    return _attempt_out(attempt)


@router.post("/{attempt_id}/submit", response_model=QuizResult)
def submit_quiz(
    attempt_id: str,
    payload: QuizSubmitRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> QuizResult:
    """Grade submitted answers server-side and persist the result."""
    enforce_rate_limit(request, "quiz:submit", 120, 3600, suffix=user.id)

    attempt = _get_attempt(db, user.id, attempt_id)
    if attempt.status == "completed":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This quiz has already been submitted.",
        )

    questions = attempt.questions or []
    if not questions:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="This quiz has no questions to grade.",
        )

    # Keep only responses for questions that belong to this attempt.
    known_ids = {str(q.get("id", "")) for q in questions}
    validated = _validate_answers_payload(payload.answers, known_ids)
    answers: dict[str, Any] = {qid: value for qid, value in validated.items() if value is not None}

    now = utcnow()
    if attempt.deadline_at is not None and now > attempt.deadline_at + timedelta(seconds=30):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The timer for this quiz has expired. Start a new quiz to try again.",
        )
    elapsed = max(0, int((now - attempt.started_at).total_seconds())) if attempt.started_at else 0
    result = build_result(attempt.id, questions, answers, elapsed)

    updated = db.execute(
        update(QuizAttempt)
        .where(
            QuizAttempt.id == attempt.id,
            QuizAttempt.user_id == user.id,
            QuizAttempt.status == "in_progress",
        )
        .values(
            answers=answers,
            score=int(result["score"]),
            total=int(result["total"]),
            percentage=float(result["percentage"]),
            completed_at=now,
            status="completed",
        )
    )
    if updated.rowcount != 1:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This quiz has already been submitted.",
        )
    db.commit()
    from app.services.events import publish_event

    publish_event(
        user.id,
        "quiz.updated",
        {
            "action": "completed",
            "quiz_id": attempt.id,
            "score": int(result["score"]),
            "total": int(result["total"]),
            "percentage": float(result["percentage"]),
        },
    )
    dispatch_event_async(
        user.id,
        "quiz.completed",
        {
            "quiz_id": attempt.id,
            "score": int(result["score"]),
            "total": int(result["total"]),
            "percentage": float(result["percentage"]),
        },
    )

    result["passed"] = result["percentage"] >= _PASS_THRESHOLD
    return QuizResult(**result)


@router.delete("/{attempt_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_quiz_attempt(
    attempt_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    """Delete a quiz attempt from history."""
    attempt = _get_attempt(db, user.id, attempt_id)
    db.delete(attempt)
    db.commit()
    from app.services.events import publish_event

    publish_event(user.id, "quiz.updated", {"action": "deleted", "quiz_id": attempt_id})
    return Response(status_code=status.HTTP_204_NO_CONTENT)
