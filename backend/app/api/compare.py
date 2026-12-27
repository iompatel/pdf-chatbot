from __future__ import annotations

import csv
import io
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session, load_only

from app.api.deps import enforce_rate_limit, get_current_user
from app.core.db import get_db
from app.models import Document, DocumentChunk, User, utcnow
from app.serializers import iso
from app.services.access import accessible_documents_clause
from app.services.export import sanitize_csv_cell
from app.services.limits import resolve_user_limits
from app.services.retrieval import RetrievedChunk, best_snippet, retrieve
from app.services.runtime_config import is_feature_enabled
from app.services.text import truncate

router = APIRouter(prefix="/compare", tags=["compare"])

DEFAULT_CRITERIA = [
    "Overview",
    "Key figures & metrics",
    "Dates & deadlines",
    "Risks & obligations",
    "Key takeaways",
]


class CompareRequest(BaseModel):
    document_ids: list[str] = Field(min_length=2, max_length=5)
    criteria: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(default=None, max_length=8)


class CompareExportRequest(CompareRequest):
    format: Literal["md", "csv", "pdf"] = "md"


def _require_compare_flag(db: Session, user: User) -> None:
    if not is_feature_enabled(db, "document_compare", user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Document comparison is disabled for your account.",
        )
    features = resolve_user_limits(db, user).get("features") or {}
    if not bool(features.get("compare", False)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Document comparison is not included in your current plan.",
        )


def _suggest_criteria(db: Session, docs: list[Document]) -> list[str]:
    doc_ids = [d.id for d in docs]
    rows = db.execute(
        select(DocumentChunk.section_title, func.count(DocumentChunk.id))
        .where(DocumentChunk.document_id.in_(doc_ids), DocumentChunk.section_title.is_not(None))
        .group_by(DocumentChunk.section_title)
        .order_by(func.count(DocumentChunk.id).desc())
        .limit(12)
    ).all()
    criteria: list[str] = []
    for title, _count in rows:
        cleaned = " ".join(str(title or "").split())
        if 3 <= len(cleaned) <= 80 and cleaned.lower() not in {c.lower() for c in criteria}:
            criteria.append(cleaned)
        if len(criteria) >= 5:
            break
    for fallback in DEFAULT_CRITERIA:
        if len(criteria) >= 3:
            break
        if fallback.lower() not in {c.lower() for c in criteria}:
            criteria.append(fallback)
    return criteria[:6]


def build_comparison(db: Session, user: User, payload: CompareRequest) -> dict[str, Any]:
    _require_compare_flag(db, user)
    ids = list(dict.fromkeys(payload.document_ids))
    if len(ids) < 2 or len(ids) > 5:
        raise HTTPException(status_code=422, detail="Choose between 2 and 5 documents to compare.")
    docs = list(
        db.scalars(
            select(Document).where(accessible_documents_clause(user.id), Document.id.in_(ids))
        ).all()
    )
    if len(docs) != len(ids):
        raise HTTPException(status_code=404, detail="One or more documents were not found.")
    by_id = {doc.id: doc for doc in docs}
    docs = [by_id[doc_id] for doc_id in ids]
    non_ready = [doc.title for doc in docs if doc.status != "ready"]
    if non_ready:
        raise HTTPException(status_code=409, detail="All compared documents must be ready. Still indexing: " + ", ".join(non_ready))

    criteria = [c.strip() for c in (payload.criteria or []) if c and c.strip()]
    if not criteria:
        criteria = _suggest_criteria(db, docs)
    criteria = list(dict.fromkeys(criteria))[:8]

    chunks_by_doc: dict[str, list[DocumentChunk]] = {doc.id: [] for doc in docs}
    for row in db.scalars(
        select(DocumentChunk)
        .options(
            load_only(
                DocumentChunk.id,
                DocumentChunk.document_id,
                DocumentChunk.chunk_index,
                DocumentChunk.page_number,
                DocumentChunk.section_title,
                DocumentChunk.content,
                DocumentChunk.bbox_json,
            )
        )
        .where(DocumentChunk.document_id.in_(ids))
        .order_by(DocumentChunk.chunk_index.asc())
    ).all():
        chunks_by_doc.setdefault(row.document_id, []).append(row)

    rows: list[dict[str, Any]] = []
    for criterion in criteria:
        cells: list[dict[str, Any]] = []
        criterion_lower = criterion.lower()
        terms = [t for t in criterion_lower.replace("&", " ").split() if len(t) > 3]
        result = retrieve(
            db,
            user_id=user.id,
            query=criterion,
            document_ids=ids,
            top_n=max(6, len(docs) * 2),
        )
        chunks_for_criterion: dict[str, list[RetrievedChunk]] = {doc.id: [] for doc in docs}
        for matched in result.chunks:
            chunks_for_criterion.setdefault(matched.document_id, []).append(matched)
        for doc in docs:
            doc_chunks = chunks_for_criterion.get(doc.id) or []
            chunk = doc_chunks[0] if doc_chunks else None
            found = bool(
                chunk and (result.sufficient_evidence or chunk.coverage > 0 or chunk.keyword_score > 0)
            )
            if not found:
                for candidate in chunks_by_doc.get(doc.id, []):
                    section = (candidate.section_title or "").lower()
                    if terms and any(term in section for term in terms):
                        chunk = RetrievedChunk(
                            chunk_id=candidate.id,
                            document_id=doc.id,
                            document_name=doc.original_name,
                            document_title=doc.title,
                            page_number=candidate.page_number,
                            section_title=candidate.section_title,
                            content=candidate.content,
                            bbox_json=candidate.bbox_json,
                        )
                        found = True
                        break
            if not found and criterion_lower in {"overview", "summary", "key takeaways", "conclusions"} and chunks_by_doc.get(doc.id):
                candidate = chunks_by_doc[doc.id][0]
                chunk = RetrievedChunk(
                    chunk_id=candidate.id,
                    document_id=doc.id,
                    document_name=doc.original_name,
                    document_title=doc.title,
                    page_number=candidate.page_number,
                    section_title=candidate.section_title,
                    content=candidate.content,
                    bbox_json=candidate.bbox_json,
                )
                found = True
            if found and chunk is not None:
                text = chunk.snippet or best_snippet(chunk.content, criterion) or truncate(chunk.content, 260)
                citation = {
                    "chunk_id": chunk.chunk_id,
                    "document_id": doc.id,
                    "document_name": doc.original_name,
                    "document_title": doc.title,
                    "page_number": chunk.page_number,
                    "section_title": chunk.section_title,
                    "snippet": text,
                    "bbox_json": chunk.bbox_json,
                }
                cells.append({"document_id": doc.id, "found": True, "text": truncate(text, 300), "citation": citation})
            else:
                cells.append({"document_id": doc.id, "found": False, "text": "No directly supporting passage found.", "citation": None})
        rows.append({"criterion": criterion, "cells": cells})

    return {
        "documents": [
            {
                "id": doc.id,
                "title": doc.title,
                "original_name": doc.original_name,
                "page_count": doc.page_count,
            }
            for doc in docs
        ],
        "criteria": criteria,
        "rows": rows,
        "generated_at": iso(utcnow()),
    }


@router.post("")
def compare_documents(
    payload: CompareRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict[str, Any]:
    enforce_rate_limit(request, "compare:run", 30, 3600, suffix=user.id)
    return build_comparison(db, user, payload)


def _md_cell(value: Any) -> str:
    return " ".join(str(value or "").replace("|", " ").replace("\r", " ").replace("\n", " ").split())


def _matrix_markdown(matrix: dict[str, Any]) -> str:
    docs = matrix["documents"]
    lines = ["# Document Comparison", ""]
    header = "| Criterion | " + " | ".join(_md_cell(doc["title"]) for doc in docs) + " |"
    sep = "| --- | " + " | ".join("---" for _ in docs) + " |"
    lines.extend([header, sep])
    for row in matrix["rows"]:
        cells = []
        for cell in row["cells"]:
            if cell["found"] and cell.get("citation"):
                page = cell["citation"].get("page_number")
                cells.append(f"{_md_cell(cell['text'])} [p.{page}]")
            else:
                cells.append(_md_cell(cell["text"]))
        lines.append("| " + _md_cell(row["criterion"]) + " | " + " | ".join(cells) + " |")
    lines.extend(["", "## Citations", ""])
    for doc in docs:
        lines.append(f"### {_md_cell(doc['title'])}")
        for row in matrix["rows"]:
            cell = next((c for c in row["cells"] if c["document_id"] == doc["id"]), None)
            if cell and cell.get("citation"):
                cit = cell["citation"]
                section = f" · {_md_cell(cit['section_title'])}" if cit.get("section_title") else ""
                lines.append(f"- **{_md_cell(row['criterion'])}** — page {cit['page_number']}{section}: “{_md_cell(cit['snippet'])}”")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _matrix_csv(matrix: dict[str, Any]) -> str:
    docs = matrix["documents"]
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Criterion", *[sanitize_csv_cell(f"{doc['title']} (page)") for doc in docs]])
    for row in matrix["rows"]:
        values = []
        for cell in row["cells"]:
            if cell["found"] and cell.get("citation"):
                values.append(sanitize_csv_cell(f"{cell['text']} [p.{cell['citation'].get('page_number')}]"))
            else:
                values.append(sanitize_csv_cell(cell["text"]))
        writer.writerow([sanitize_csv_cell(row["criterion"]), *values])
    return buffer.getvalue()


def _matrix_pdf(matrix: dict[str, Any]) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    docs = matrix["documents"]
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=landscape(A4),
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title="Document Comparison",
    )
    styles = getSampleStyleSheet()
    cell_style = ParagraphStyle("Cell", parent=styles["Normal"], fontSize=7.5, leading=10)
    head_style = ParagraphStyle("Head", parent=styles["Normal"], fontSize=8.5, leading=11, fontName="Helvetica-Bold")
    data: list[list[Any]] = [[Paragraph("Criterion", head_style), *[Paragraph(escape(d["title"]), head_style) for d in docs]]]
    for row in matrix["rows"]:
        cells = [Paragraph(escape(row["criterion"]), head_style)]
        for cell in row["cells"]:
            text = escape(cell["text"])
            if cell["found"] and cell.get("citation"):
                text += f" <i>[p.{cell['citation'].get('page_number')}]</i>"
            cells.append(Paragraph(text, cell_style))
        data.append(cells)
    width = (landscape(A4)[0] - 28 * mm)
    first_col = width * 0.16
    other = (width - first_col) / max(1, len(docs))
    table = Table(data, colWidths=[first_col, *[other for _ in docs]], repeatRows=1)
    table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#C7C7CC")),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#EFEFF4")),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 4),
                ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story = [Paragraph("Document Comparison", styles["Title"]), Spacer(1, 6), table]
    doc.build(story)
    return buffer.getvalue()


@router.post("/export")
def export_comparison(
    payload: CompareExportRequest,
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    enforce_rate_limit(request, "compare:export", 30, 3600, suffix=user.id)
    matrix = build_comparison(db, user, payload)
    stamp = utcnow().strftime("%Y%m%d")
    if payload.format == "csv":
        return Response(
            content=_matrix_csv(matrix),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="document-comparison-{stamp}.csv"',
                "Cache-Control": "no-store",
            },
        )
    if payload.format == "pdf":
        return Response(
            content=_matrix_pdf(matrix),
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="document-comparison-{stamp}.pdf"',
                "Cache-Control": "no-store",
            },
        )
    return Response(
        content=_matrix_markdown(matrix),
        media_type="text/markdown; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="document-comparison-{stamp}.md"',
            "Cache-Control": "no-store",
        },
    )
