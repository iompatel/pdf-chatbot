from __future__ import annotations

import io
import re
from datetime import datetime, timezone
from typing import Any
from xml.sax.saxutils import escape

from app.models import Conversation, Message, MessageCitation

SCOPE_LABELS = {"selected": "Selected PDFs", "collection": "Collection", "all": "All Library"}


def _fmt_date() -> str:
    return datetime.now(timezone.utc).strftime("%B %d, %Y · %H:%M UTC")


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (slug or "conversation")[:48]


def _scope_line(conversation: Conversation, collection_name: str | None, doc_titles: list[str]) -> str:
    label = SCOPE_LABELS.get(conversation.scope_mode, "Selected PDFs")
    if conversation.scope_mode == "collection" and collection_name:
        label = f"Collection · {collection_name}"
    if doc_titles:
        label += f" — {', '.join(doc_titles)}"
    return label


def _sources_block(citations: list[MessageCitation]) -> str:
    lines: list[str] = []
    ordered = sorted(citations, key=lambda c: c.citation_num)
    for c in ordered:
        section = f" · {c.section_title}" if c.section_title else ""
        lines.append(f"{c.citation_num}. **{c.document_name}** — page {c.page_number}{section}")
        snippet = " ".join((c.snippet or "").split())
        if snippet:
            lines.append(f"   > {snippet}")
    return "\n".join(lines)


def build_markdown(
    conversation: Conversation,
    messages: list[Message],
    *,
    collection_name: str | None = None,
    doc_titles: list[str] | None = None,
) -> str:
    parts: list[str] = [
        f"# {conversation.title}",
        "",
        f"_Exported from PDF Chatbot (RAG) · {_fmt_date()}_",
        "",
        f"**Scope:** {_scope_line(conversation, collection_name, doc_titles or [])}",
        "",
        "---",
        "",
    ]
    if not messages:
        parts.append("_No messages in this conversation yet._")
    for msg in messages:
        if msg.role == "user":
            parts.extend(["### You", "", msg.content.strip(), "", "---", ""])
        elif msg.role == "assistant":
            parts.extend(["### PDF Chatbot", "", msg.content.strip(), ""])
            if msg.citations:
                parts.extend(["#### Sources", "", _sources_block(list(msg.citations)), ""])
            parts.extend(["---", ""])
    return "\n".join(parts).rstrip() + "\n"


def _md_inline_to_plain(text: str) -> str:
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"(\*\*|__)(.*?)\1", r"\2", text)
    text = re.sub(r"(`)(.*?)\1", r"\2", text)
    text = re.sub(r"^#{1,6}\s*", "", text)
    return text


def build_text(
    conversation: Conversation,
    messages: list[Message],
    *,
    collection_name: str | None = None,
    doc_titles: list[str] | None = None,
) -> str:
    lines: list[str] = [
        conversation.title.upper(),
        "=" * max(8, len(conversation.title)),
        f"Exported from PDF Chatbot (RAG) · {_fmt_date()}",
        f"Scope: {_scope_line(conversation, collection_name, doc_titles or [])}",
        "",
    ]
    for msg in messages:
        if msg.role == "user":
            lines.extend(["YOU:", msg.content.strip(), "", "-" * 40, ""])
        elif msg.role == "assistant":
            lines.append("PDF CHATBOT:")
            for raw in msg.content.splitlines():
                line = _md_inline_to_plain(raw)
                line = re.sub(r"^\s*[-*]\s+", "  • ", line)
                line = re.sub(r"^\s*>\s?", "  > ", line)
                lines.append(line)
            if msg.citations:
                lines.append("")
                lines.append("SOURCES:")
                for c in sorted(msg.citations, key=lambda x: x.citation_num):
                    section = f" · {c.section_title}" if c.section_title else ""
                    lines.append(f"  [{c.citation_num}] {c.document_name} — page {c.page_number}{section}")
                    snippet = " ".join((c.snippet or "").split())
                    if snippet:
                        lines.append(f"      \"{snippet}\"")
            lines.extend(["", "-" * 40, ""])
    return "\n".join(lines).rstrip() + "\n"


def build_pdf(
    conversation: Conversation,
    messages: list[Message],
    *,
    collection_name: str | None = None,
    doc_titles: list[str] | None = None,
) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=20 * mm,
        rightMargin=20 * mm,
        topMargin=18 * mm,
        bottomMargin=18 * mm,
        title=conversation.title,
        author="PDF Chatbot (RAG)",
    )
    base = getSampleStyleSheet()
    styles = {
        "title": ParagraphStyle("PdfTitle", parent=base["Title"], fontName="Helvetica-Bold", fontSize=20, leading=24, alignment=0, spaceAfter=4, textColor=colors.HexColor("#1C1C1E")),
        "meta": ParagraphStyle("PdfMeta", parent=base["Normal"], fontName="Helvetica", fontSize=8.5, leading=12, textColor=colors.HexColor("#636366"), spaceAfter=2),
        "role_user": ParagraphStyle("PdfRoleUser", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=9, leading=12, textColor=colors.HexColor("#007AFF"), spaceBefore=12, spaceAfter=3),
        "role_ai": ParagraphStyle("PdfRoleAi", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=9, leading=12, textColor=colors.HexColor("#5856D6"), spaceBefore=12, spaceAfter=3),
        "body": ParagraphStyle("PdfBody", parent=base["Normal"], fontName="Helvetica", fontSize=10, leading=14.5, textColor=colors.HexColor("#1C1C1E"), spaceAfter=4),
        "bullet": ParagraphStyle("PdfBullet", parent=base["Normal"], fontName="Helvetica", fontSize=10, leading=14.5, leftIndent=12, bulletIndent=2, textColor=colors.HexColor("#1C1C1E"), spaceAfter=3),
        "quote": ParagraphStyle("PdfQuote", parent=base["Normal"], fontName="Helvetica-Oblique", fontSize=10, leading=14.5, leftIndent=14, textColor=colors.HexColor("#636366"), spaceAfter=4),
        "table": ParagraphStyle("PdfTable", parent=base["Normal"], fontName="Courier", fontSize=7.2, leading=9.6, textColor=colors.HexColor("#3A3A3C"), spaceAfter=4),
        "table_cell": ParagraphStyle("PdfTableCell", parent=base["Normal"], fontName="Helvetica", fontSize=7.8, leading=10.2, textColor=colors.HexColor("#3A3A3C"), spaceAfter=0, wordWrap="CJK"),
        "table_head": ParagraphStyle("PdfTableHead", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=7.8, leading=10.2, textColor=colors.HexColor("#1C1C1E"), spaceAfter=0, wordWrap="CJK"),
        "source_head": ParagraphStyle("PdfSourceHead", parent=base["Normal"], fontName="Helvetica-Bold", fontSize=8.5, leading=11, textColor=colors.HexColor("#636366"), spaceBefore=8, spaceAfter=2),
        "source": ParagraphStyle("PdfSource", parent=base["Normal"], fontName="Helvetica", fontSize=8.5, leading=11.5, textColor=colors.HexColor("#3A3A3C"), leftIndent=10, spaceAfter=3),
    }

    story: list = [
        Paragraph(escape(conversation.title), styles["title"]),
        Paragraph(f"Exported from PDF Chatbot (RAG) · {escape(_fmt_date())}", styles["meta"]),
        Paragraph(f"Scope: {escape(_scope_line(conversation, collection_name, doc_titles or []))}", styles["meta"]),
        Spacer(1, 8),
    ]
    if not messages:
        story.append(Paragraph("No messages in this conversation yet.", styles["body"]))

    def _render_table(rows_raw: list[str]) -> None:
        parsed_rows: list[list[str]] = []
        for raw_row in rows_raw:
            cells = [c.strip() for c in raw_row.strip().strip("|").split("|")]
            if cells:
                parsed_rows.append(cells)
        if not parsed_rows:
            return
        col_count = max(len(r) for r in parsed_rows)
        if col_count == 0 or col_count > 10:
            story.append(Preformatted("\n".join(rows_raw), styles["table"], maxLineLength=95))
            return
        normalized = [r + [""] * (col_count - len(r)) for r in parsed_rows]
        cell_style = styles["table_cell"]
        head_style = styles["table_head"]
        data = [
            [
                Paragraph(escape(_md_inline_to_plain(cell)), head_style if r_idx == 0 else cell_style)
                for cell in row
            ]
            for r_idx, row in enumerate(normalized)
        ]
        # Allocate proportional widths capped to keep narrow columns readable within doc.width.
        weights = [max(4, min(40, max((len(row[c]) for row in normalized), default=4))) for c in range(col_count)]
        total_weight = sum(weights) or col_count
        col_widths = [doc.width * (w / total_weight) for w in weights]
        table = Table(data, colWidths=col_widths, repeatRows=1)
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#F2F2F7")),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D1D1D6")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        story.append(table)
        story.append(Spacer(1, 4))

    def emit_markdown(text: str) -> None:
        pending_table: list[str] = []
        for raw in (text or "").splitlines():
            line = raw.rstrip()
            if line.strip().startswith("|") and line.strip().endswith("|"):
                if not re.fullmatch(r"\|?[\s:\-|]+\|?", line.strip()):
                    pending_table.append(line.strip())
                continue
            if pending_table:
                _render_table(pending_table)
                pending_table = []
            stripped = line.strip()
            if not stripped:
                story.append(Spacer(1, 3))
                continue
            if stripped.startswith(">"):
                content = _md_inline_to_plain(stripped.lstrip("> ").strip())
                story.append(Paragraph(escape(content), styles["quote"]))
                continue
            bullet = re.match(r"^\s*[-*•]\s+(.*)$", line)
            if bullet:
                content = _md_inline_to_plain(bullet.group(1).strip())
                story.append(Paragraph(escape(content), styles["bullet"], bulletText="•"))
                continue
            if re.match(r"^\s*\|?\s*:?-{3,}", stripped):
                continue
            content = _md_inline_to_plain(stripped)
            story.append(Paragraph(escape(content), styles["body"]))
        if pending_table:
            _render_table(pending_table)

    for msg in messages:
        if msg.role == "user":
            story.append(Paragraph("YOU", styles["role_user"]))
            emit_markdown(msg.content)
        elif msg.role == "assistant":
            story.append(Paragraph("PDF CHATBOT", styles["role_ai"]))
            emit_markdown(msg.content)
            if msg.citations:
                story.append(Spacer(1, 4))
                story.append(Paragraph("SOURCES", styles["source_head"]))
                for c in sorted(msg.citations, key=lambda x: x.citation_num):
                    section = f" · {escape(c.section_title)}" if c.section_title else ""
                    snippet = " ".join((c.snippet or "").split())
                    body = f"[{c.citation_num}] <b>{escape(c.document_name)}</b> — page {c.page_number}{section}"
                    if snippet:
                        body += f"<br/><i>“{escape(snippet)}”</i>"
                    story.append(Paragraph(body, styles["source"]))

    doc.build(story)
    return buffer.getvalue()


def export_conversation(
    conversation: Conversation,
    messages: list[Message],
    fmt: str,
    *,
    collection_name: str | None = None,
    doc_titles: list[str] | None = None,
) -> tuple[bytes, str, str]:
    """Return (payload, media_type, filename)."""
    slug = _slugify(conversation.title)
    if fmt == "pdf":
        return (
            build_pdf(conversation, messages, collection_name=collection_name, doc_titles=doc_titles),
            "application/pdf",
            f"{slug}.pdf",
        )
    if fmt == "txt":
        return (
            build_text(conversation, messages, collection_name=collection_name, doc_titles=doc_titles).encode("utf-8"),
            "text/plain; charset=utf-8",
            f"{slug}.txt",
        )
    return (
        build_markdown(conversation, messages, collection_name=collection_name, doc_titles=doc_titles).encode("utf-8"),
        "text/markdown; charset=utf-8",
        f"{slug}.md",
    )


def note_to_markdown(note) -> str:
    lines = [f"# {note.title or 'Saved note'}", ""]
    if getattr(note, "folder", None):
        lines.extend([f"_Folder: {note.folder}_", ""])
    lines.append((note.content or "").strip())
    citations = note.citations_json or []
    if citations:
        lines.extend(["", "## Sources", ""])
        for idx, citation in enumerate(citations, start=1):
            name = citation.get("document_name") or citation.get("documentName") or "Document"
            page = citation.get("page") or citation.get("page_number")
            section = citation.get("section") or citation.get("section_title")
            extra = f" — page {page}" if page else ""
            sec = f" · {section}" if section else ""
            lines.append(f"{idx}. **{name}**{extra}{sec}")
            snippet = " ".join(str(citation.get("snippet") or "").split())
            if snippet:
                lines.append(f"   > {snippet}")
    return "\n".join(lines).rstrip() + "\n"


def note_to_pdf(note) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=16 * mm, title=note.title or "Saved note")
    base = getSampleStyleSheet()
    body = ParagraphStyle("NoteBody", parent=base["Normal"], fontSize=10.5, leading=15, spaceAfter=6)
    story = [Paragraph(escape(note.title or "Saved note"), base["Title"])]
    if getattr(note, "folder", None):
        story.append(Paragraph(escape(f"Folder: {note.folder}"), body))
    story.append(Spacer(1, 6))
    for raw in (note.content or "").splitlines():
        line = raw.strip()
        if not line:
            story.append(Spacer(1, 3))
            continue
        line = re.sub(r"^#{1,6}\s*", "", line)
        line = re.sub(r"^\s*[-*•]\s+", "• ", line)
        story.append(Paragraph(escape(_md_inline_to_plain(line)), body))
    citations = note.citations_json or []
    if citations:
        story.append(Spacer(1, 8))
        story.append(Paragraph("Sources", base["Heading2"]))
        for idx, citation in enumerate(citations, start=1):
            name = citation.get("document_name") or "Document"
            page = citation.get("page") or citation.get("page_number")
            snippet = " ".join(str(citation.get("snippet") or "").split())
            text = f"[{idx}] <b>{escape(str(name))}</b>"
            if page:
                text += f" — page {escape(str(page))}"
            if snippet:
                text += f"<br/><i>“{escape(snippet)}”</i>"
            story.append(Paragraph(text, body))
    doc.build(story)
    return buffer.getvalue()


def sanitize_csv_cell(value: Any) -> Any:
    """Neutralize spreadsheet formula triggers in exported cells."""
    if value is None:
        return value
    text = str(value)
    if text and (
        text[0] in ("=", "+", "-", "@", "\t", "\r", "\n")
        or text.lstrip(" \t\r\n")[:1] in ("=", "+", "-", "@")
    ):
        return "'" + text
    return text


def note_to_anki_csv(note) -> str:
    import csv

    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["Front", "Back"])
    front = escape((note.title or "Saved note").strip())
    back = escape(_md_inline_to_plain(note.content or "").strip())
    citations = note.citations_json or []
    if citations:
        sources = []
        for citation in citations:
            name = escape(str(citation.get("document_name") or "Document"))
            page = citation.get("page") or citation.get("page_number")
            sources.append(f"{name}{' p.' + escape(str(page)) if page else ''}")
        back += "\n\nSources: " + "; ".join(sources)
    writer.writerow([sanitize_csv_cell(front), sanitize_csv_cell(back)])
    return buffer.getvalue()
