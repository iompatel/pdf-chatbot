from __future__ import annotations

import argparse
import hashlib
import io
import logging
import re
import threading
from datetime import timedelta
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.db import init_db, session_scope
from app.core.security import hash_password
from app.core.storage import get_storage
from app.models import (
    Collection,
    Conversation,
    ConversationDocument,
    Document,
    Message,
    SavedNote,
    User,
    utcnow,
)
from app.services.ingestion import ingestion_manager
from app.services.rag import stream_rag_response

logger = logging.getLogger(__name__)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SEED_SETTINGS_LOCK = threading.Lock()


def _build_pdf(title: str, subtitle: str, blocks: list[tuple[str, Any]]) -> bytes:
    """Render a demo PDF. Block kinds: ``h2``, ``p``, ``table`` and ``pagebreak``."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=LETTER,
        leftMargin=0.9 * inch,
        rightMargin=0.9 * inch,
        topMargin=0.85 * inch,
        bottomMargin=0.85 * inch,
        title=title,
        author="Nimbus Analytics",
    )
    base = getSampleStyleSheet()
    styles = {
        "title": ParagraphStyle(
            "SeedTitle", parent=base["Title"], fontName="Helvetica-Bold", fontSize=22, leading=26,
            alignment=0, spaceAfter=2, textColor=colors.HexColor("#111827"),
        ),
        "subtitle": ParagraphStyle(
            "SeedSubtitle", parent=base["Normal"], fontName="Helvetica", fontSize=10, leading=14,
            textColor=colors.HexColor("#6B7280"), spaceAfter=14,
        ),
        "h2": ParagraphStyle(
            "SeedH2", parent=base["Heading2"], fontName="Helvetica-Bold", fontSize=14, leading=18,
            spaceBefore=12, spaceAfter=5, textColor=colors.HexColor("#111827"),
        ),
        "p": ParagraphStyle(
            "SeedP", parent=base["Normal"], fontName="Helvetica", fontSize=10.5, leading=15.5,
            spaceAfter=8, textColor=colors.HexColor("#1F2937"),
        ),
    }
    story: list[Any] = [Paragraph(title, styles["title"]), Paragraph(subtitle, styles["subtitle"])]
    for kind, value in blocks:
        if kind == "pagebreak":
            story.append(PageBreak())
        elif kind == "h2":
            story.append(Paragraph(value, styles["h2"]))
        elif kind == "p":
            story.append(Paragraph(value, styles["p"]))
        elif kind == "table":
            rows = value
            table = Table(rows, colWidths=[1.9 * inch, 1.6 * inch, 1.9 * inch])
            table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E5E7EB")),
                        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                        ("FONTNAME", (0, 1), (-1, -1), "Helvetica"),
                        ("FONTSIZE", (0, 0), (-1, -1), 9.5),
                        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#9CA3AF")),
                        ("TOPPADDING", (0, 0), (-1, -1), 5),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                        ("LEFTPADDING", (0, 0), (-1, -1), 6),
                    ]
                )
            )
            story.append(Spacer(1, 2))
            story.append(table)
            story.append(Spacer(1, 10))

    def _decorate(canv: Any, doc_obj: Any) -> None:
        canv.saveState()
        canv.setStrokeColor(colors.HexColor("#D1D5DB"))
        canv.setLineWidth(0.6)
        canv.line(0.9 * inch, 0.66 * inch, LETTER[0] - 0.9 * inch, 0.66 * inch)
        canv.setFont("Helvetica", 8)
        canv.setFillColor(colors.HexColor("#6B7280"))
        if doc_obj.page > 1:
            canv.drawString(0.9 * inch, 0.5 * inch, f"{title} · Nimbus Analytics")
        else:
            canv.drawString(0.9 * inch, 0.5 * inch, "Nimbus Analytics · Internal document")
        canv.drawRightString(LETTER[0] - 0.9 * inch, 0.5 * inch, f"Page {doc_obj.page}")
        canv.restoreState()

    doc.build(story, onFirstPage=_decorate, onLaterPages=_decorate)
    return buffer.getvalue()


SAMPLE_DOCS: list[dict[str, Any]] = [
    {
        "key": "q3",
        "filename": "Q3 Financial Report.pdf",
        "title": "Q3 Financial Report",
        "subtitle": "Nimbus Analytics · Fiscal Year 2026 · Third Quarter",
        "collection": "Finance",
        "tags": ["finance", "q3", "report"],
        "blocks": [
            ("h2", "Executive Summary"),
            ("p", "Nimbus Analytics closed the third quarter of fiscal year 2026 with revenue of $4.82 million, an increase of 18% compared with the third quarter of fiscal year 2025. Gross margin improved to 71% as infrastructure costs per active customer declined. The company ended the quarter with 1,240 business customers and a net revenue retention rate of 112%."),
            ("h2", "Revenue by Segment"),
            ("table", [["Segment", "Q3 FY2026 Revenue", "Share of Revenue"], ["Enterprise", "$2.31 million", "48%"], ["Mid-market", "$1.54 million", "32%"], ["Small business", "$0.97 million", "20%"]]),
            ("p", "Enterprise subscriptions generated $2.31 million, or 48% of total revenue. Mid-market customers contributed $1.54 million, and small business plans contributed $0.97 million. No single customer represented more than 4% of quarterly revenue."),
            ("pagebreak", None),
            ("h2", "Operating Expenses"),
            ("p", "Total operating expenses were $3.36 million in the third quarter. Research and development spending was $1.12 million, sales and marketing was $1.38 million, and general and administrative costs were $0.86 million. Customer churn fell to 2.1%, down from 2.9% a year earlier."),
            ("h2", "Customers and Retention"),
            ("p", "The company ended the third quarter with 1,240 business customers, up from 1,105 a year earlier. Net revenue retention was 112%, and average revenue per customer rose 6% year over year to $3,890. Enterprise customers accounted for 61% of net new annual contract value during the quarter."),
            ("h2", "Product Highlights"),
            ("p", "The platform team shipped automated citation highlighting for shared workspaces and a redesigned document library. Usage of saved answers increased 42% quarter over quarter, and mobile sessions now account for 19% of weekly active users."),
            ("pagebreak", None),
            ("h2", "Balance Sheet and Cash Flow"),
            ("p", "Cash and cash equivalents totaled $28.4 million at the end of the third quarter. Operating cash flow was $1.65 million and free cash flow was $1.21 million. Deferred revenue increased to $6.9 million, reflecting strong annual billing, and the company has no outstanding debt."),
            ("h2", "People"),
            ("p", "Nimbus Analytics employed 212 people at the end of the third quarter, including 84 in engineering and product. Headcount grew 9% from the second quarter, primarily through hiring in the platform and customer success teams."),
            ("h2", "Shareholder Updates"),
            ("p", "The board of directors authorized the repurchase of up to 2% of outstanding shares over the next twelve months. No shares were repurchased during the third quarter. The next annual shareholder meeting will be held in March 2027."),
            ("pagebreak", None),
            ("h2", "Outlook"),
            ("p", "Management expects fourth quarter revenue between $5.10 million and $5.25 million, reflecting typical year-end renewals. The company plans to hire 14 engineers in product and platform teams during the fourth quarter and expects gross margin to remain above 70%. Full-year revenue guidance is $17.6 million to $17.8 million."),
            ("h2", "Risks and Uncertainties"),
            ("p", "Results may vary because of longer enterprise sales cycles, foreign currency movements, and competition from larger analytics vendors. A significant portion of revenue is denominated in US dollars, while roughly 11% of expenses are incurred in euros and British pounds. Hiring 14 engineers in the fourth quarter depends on prevailing labor market conditions."),
            ("h2", "About Nimbus Analytics"),
            ("p", "Nimbus Analytics is a privately held software company founded in 2019 and headquartered in Chicago, Illinois. Its platform helps operations teams search, compare, and act on the documents that run their business."),
        ],
    },
    {
        "key": "q4",
        "filename": "Q4 Financial Report.pdf",
        "title": "Q4 Financial Report",
        "subtitle": "Nimbus Analytics · Fiscal Year 2026 · Fourth Quarter",
        "collection": "Finance",
        "tags": ["finance", "q4", "report"],
        "blocks": [
            ("h2", "Executive Summary"),
            ("p", "Nimbus Analytics reported fourth quarter revenue of $5.31 million, up 10.2% quarter over quarter and 24% year over year. Gross margin reached 73%, and the company finished the year with 1,385 business customers. Net revenue retention was 115%."),
            ("h2", "Revenue by Segment"),
            ("table", [["Segment", "Q4 FY2026 Revenue", "Share of Revenue"], ["Enterprise", "$2.79 million", "52.5%"], ["Mid-market", "$1.59 million", "30%"], ["Small business", "$0.93 million", "17.5%"]]),
            ("p", "Enterprise subscriptions generated $2.79 million, or 52.5% of revenue. Mid-market contributed $1.59 million. Small business revenue declined 4% quarter over quarter to $0.93 million because of the self-serve pricing change introduced in November."),
            ("pagebreak", None),
            ("h2", "Operating Expenses"),
            ("p", "Total operating expenses were $3.58 million. Research and development spending was $1.29 million, sales and marketing was $1.41 million, and general and administrative costs were $0.88 million. Customer churn improved to 1.8%."),
            ("h2", "Customers and Retention"),
            ("p", "Nimbus Analytics finished the fourth quarter with 1,385 business customers, a net addition of 145 customers during the quarter. Net revenue retention was 115%, and average revenue per customer was $3,915. Enterprise customers represented 66% of net new annual contract value."),
            ("h2", "Product Highlights"),
            ("p", "The company introduced self-serve pricing in November, making it easier for small teams to start with the platform. Enterprise workspace controls, including audit logs and single sign-on enforcement, became generally available. Saved answers and shared collections were used by 61% of business customers."),
            ("pagebreak", None),
            ("h2", "Balance Sheet and Cash Flow"),
            ("p", "Cash and cash equivalents were $31.2 million at the end of the fourth quarter. Operating cash flow was $2.05 million and free cash flow was $1.58 million. Deferred revenue reached $8.1 million, and the company remains debt-free."),
            ("h2", "People"),
            ("p", "Headcount reached 246 employees at year end, including 98 in engineering and product. During the fourth quarter the company hired 22 people across engineering, sales, and customer success. Employee retention was 93% for the year."),
            ("h2", "Shareholder Updates"),
            ("p", "The board approved a new office lease in Austin, Texas, expected to open in the second quarter of fiscal year 2027. No shares were repurchased during the fourth quarter. The annual shareholder meeting is scheduled for March 2027."),
            ("pagebreak", None),
            ("h2", "Outlook"),
            ("p", "For the first quarter of fiscal year 2027, management guides revenue to $5.60 million to $5.75 million. The company expects to hire 20 engineers and open a second office in Austin. Gross margin is expected to be between 72% and 74%. Full-year fiscal 2027 revenue guidance is $22.4 million to $22.9 million."),
            ("h2", "Fiscal Year 2026 Summary"),
            ("p", "Full-year fiscal 2026 revenue was $17.9 million, above the guidance range of $17.6 million to $17.8 million provided in the third quarter. Gross margin for the full year was 72%. The company added 280 net new business customers during the year."),
            ("h2", "Risks and Uncertainties"),
            ("p", "Fourth quarter results included a 4% decline in small business revenue following the self-serve pricing change. Future results may be affected by enterprise sales cycles, foreign exchange rates, and the timing of new office costs in Austin. The company expects to continue investing in engineering hiring through fiscal 2027."),
        ],
    },
    {
        "key": "handbook",
        "filename": "Employee Handbook.pdf",
        "title": "Employee Handbook",
        "subtitle": "Nimbus Analytics · People Operations · 2026 Edition",
        "collection": "Handbooks",
        "tags": ["hr", "policy", "handbook"],
        "blocks": [
            ("h2", "Welcome to Nimbus Analytics"),
            ("p", "This handbook summarizes the policies, benefits, and expectations that apply to all Nimbus Analytics employees. It is a guide, not an employment contract, and managers and People Operations can answer questions about how it applies to your role."),
            ("h2", "Paid Time Off"),
            ("p", "Full-time employees receive 20 days of paid time off each calendar year in addition to 12 company holidays. Up to 5 unused vacation days may be carried over into the first quarter of the following year. Requests for more than 5 consecutive days off must be submitted at least 14 days in advance."),
            ("h2", "Remote Work Policy"),
            ("p", "Employees may work remotely up to 3 days per week with manager approval. Core collaboration hours are 10:00 a.m. to 3:00 p.m. local time. Fully remote arrangements require approval from a department head, and employees must reside in a state where the company is registered to do business."),
            ("pagebreak", None),
            ("h2", "Expenses and Travel"),
            ("p", "Employees must submit expense reports within 30 days of purchase. Any single expense over $500 requires pre-approval from a manager. Economy class airfare is required for flights under 6 hours, and hotel stays are reimbursed up to $220 per night."),
            ("h2", "Security and Confidentiality"),
            ("p", "Employees must report any suspected security incident to the security team within 24 hours. Work devices must use full-disk encryption and multi-factor authentication. Confidential company information must never be stored on personal cloud accounts or shared with external parties without written approval."),
            ("h2", "Code of Conduct"),
            ("p", "Employees are expected to treat colleagues, customers, and partners with respect and professionalism. Conflicts of interest must be disclosed to a manager and to People Operations in writing. Gifts from vendors worth more than $100 may not be accepted without approval from a department head."),
            ("pagebreak", None),
            ("h2", "Parental Leave"),
            ("p", "Eligible employees receive 16 weeks of paid parental leave following the birth, adoption, or foster placement of a child. Leave may be taken within 12 months of the birth or placement. Employees planning parental leave should notify People Operations at least 30 days in advance when possible."),
            ("h2", "Compensation and Performance"),
            ("p", "Salaries are reviewed once a year during the annual compensation cycle in March. Performance conversations take place twice a year, in June and December. Employees can view their compensation history and equity grants in the HR portal."),
            ("h2", "Benefits"),
            ("p", "The company covers 90% of medical, dental, and vision premiums for employees and 70% for dependents. Nimbus Analytics matches 401(k) contributions dollar for dollar up to 4% of salary. Each full-time employee receives an annual learning and development stipend of $2,000."),
            ("pagebreak", None),
            ("h2", "Leaves of Absence"),
            ("p", "Employees may request an unpaid personal leave of absence of up to 30 days after one year of service. Medical leaves are coordinated with the company's leave administrator and follow federal, state, and local law. Sick leave of up to 10 days per year is available for personal illness or family care."),
            ("h2", "Workplace Safety"),
            ("p", "Employees should report unsafe conditions or workplace injuries to People Operations within three business days. Emergency procedures and evacuation routes are posted in every office, and remote employees must maintain a safe and ergonomic workspace."),
            ("h2", "Questions and Acknowledgment"),
            ("p", "Questions about this handbook can be sent to People Operations. Employees are asked to acknowledge receipt of this handbook within their first week. Policies may be updated during the year, and material changes will be communicated by email."),
        ],
    },
    {
        "key": "msa",
        "filename": "Master Services Agreement.pdf",
        "title": "Master Services Agreement",
        "subtitle": "Cloudwave Systems Inc. and Nimbus Analytics, Inc. · Effective January 15, 2026",
        "collection": "Legal",
        "tags": ["legal", "contract", "msa"],
        "blocks": [
            ("h2", "Parties"),
            ("p", "This Master Services Agreement is entered into by Cloudwave Systems Inc., a Delaware corporation with offices in Austin, Texas (the Provider), and Nimbus Analytics, Inc., a Delaware corporation with offices in Chicago, Illinois (the Client), effective January 15, 2026."),
            ("h2", "Services and Fees"),
            ("p", "The Provider will deliver the services described in each Statement of Work. The Client will pay undisputed invoices within 30 days of the invoice date (Net 30). Late payments accrue interest at 1.5% per month. Annual subscription fees may be increased by no more than 5% upon renewal."),
            ("h2", "Term and Termination"),
            ("p", "Either party may terminate this Agreement for convenience with 30 days written notice. The Client may terminate immediately if the Provider commits a material breach that remains uncured for 15 days after written notice. Sections on confidentiality and limitation of liability survive termination."),
            ("pagebreak", None),
            ("h2", "Limitation of Liability"),
            ("p", "Each party's aggregate liability under this Agreement is capped at the total fees paid or payable during the 12 months preceding the claim. Neither party is liable for indirect, incidental, or consequential damages. The cap does not apply to confidentiality breaches, gross negligence, or willful misconduct."),
            ("h2", "Confidentiality and Governing Law"),
            ("p", "Each party will protect the other party's confidential information for 3 years after termination of the Agreement. This Agreement is governed by the laws of the State of Delaware, and disputes will be resolved in the state and federal courts located in New Castle County, Delaware."),
            ("pagebreak", None),
            ("h2", "Data Protection and Security"),
            ("p", "The Provider will maintain administrative, technical, and physical safeguards designed to protect Client data, including encryption in transit and at rest. The Provider must notify the Client within 48 hours after confirming a security incident affecting Client data. Client data may only be processed in the United States and the European Union."),
            ("h2", "Intellectual Property"),
            ("p", "The Client retains all rights to its data and to any materials it provides to the Provider. The Provider retains ownership of its platforms, tools, and pre-existing technology. Deliverables created specifically for the Client under a Statement of Work become the Client's property once the related fees are paid."),
            ("pagebreak", None),
            ("h2", "Insurance"),
            ("p", "The Provider will maintain commercial general liability insurance and cyber liability insurance with limits of at least $2,000,000 per claim during the term of this Agreement. Certificates of insurance will be provided to the Client upon request."),
            ("h2", "Notices"),
            ("p", "All notices under this Agreement must be in writing and delivered by email with confirmation of receipt to the addresses listed in the applicable Statement of Work. Routine operational communications may be sent through the service desk and do not constitute formal notice."),
            ("h2", "Entire Agreement"),
            ("p", "This Agreement, together with its Statements of Work and exhibits, is the entire agreement between the parties and supersedes all prior proposals and discussions. Amendments must be signed by authorized representatives of both parties."),
        ],
    },
]

COLLECTIONS = [
    {"name": "Finance", "color": "#0A84FF", "icon": "chart"},
    {"name": "Legal", "color": "#FF9500", "icon": "scale"},
    {"name": "Handbooks", "color": "#34C759", "icon": "book"},
]

SEED_CONVERSATIONS: list[dict[str, Any]] = [
    {
        "key": "compare",
        "title": "Compare Q3 vs Q4 revenue",
        "scope_mode": "collection",
        "collection": "Finance",
        "question": "Compare Q3 and Q4 revenue, gross margin, and customer churn.",
        "ago": timedelta(hours=2),
        "pin": True,
        "feedback": 1,
        "save": False,
        "tags": [],
    },
    {
        "key": "pto",
        "title": "PTO and remote work policy",
        "scope_mode": "selected",
        "documents": ["handbook"],
        "question": "How many paid time off days do employees get, and how many days can they work remotely?",
        "ago": timedelta(days=1, hours=1),
        "pin": False,
        "feedback": 1,
        "save": True,
        "tags": ["hr", "quick reference"],
    },
    {
        "key": "msa",
        "title": "Liability cap in the MSA",
        "scope_mode": "selected",
        "documents": ["msa"],
        "question": "What is the limitation of liability cap, and which claims are excluded from it?",
        "ago": timedelta(days=4, hours=3),
        "pin": False,
        "feedback": None,
        "save": True,
        "tags": ["legal", "contract review"],
    },
]


def _delete_user_with_files(db: Session, user: User) -> None:
    """Delete a user (DB rows cascade) and remove their stored PDFs."""
    storage_keys = list(db.scalars(select(Document.storage_key).where(Document.user_id == user.id)).all())
    db.delete(user)
    db.commit()
    storage = get_storage()
    for key in storage_keys:
        try:
            storage.delete(key)
        except Exception:  # pragma: no cover - best effort cleanup
            pass


def _run_seed(db: Session, *, reset: bool = False) -> dict[str, Any]:
    settings = get_settings()
    email = settings.demo_email.lower()
    existing = db.scalar(select(User).where(User.email == email))
    if existing is not None:
        if not reset:
            return {
                "created": False,
                "reason": "Demo account already exists. Re-run with --reset to rebuild it from scratch.",
            }
        _delete_user_with_files(db, existing)
        logger.info("Removed existing demo account for a clean re-seed")

    user = User(
        email=email,
        password_hash=hash_password(settings.demo_password),
        full_name="Alex Morgan",
        preferences={},
        storage_quota_b=settings.default_storage_quota_bytes,
    )
    db.add(user)
    db.flush()

    collections: dict[str, Collection] = {}
    for spec in COLLECTIONS:
        col = Collection(user_id=user.id, name=spec["name"], color=spec["color"], icon=spec["icon"])
        db.add(col)
        db.flush()
        collections[spec["name"]] = col

    storage = get_storage()
    docs: dict[str, Document] = {}
    saved_keys: list[str] = []
    try:
        for spec in SAMPLE_DOCS:
            data = _build_pdf(spec["title"], spec["subtitle"], spec["blocks"])
            col = collections[spec["collection"]]
            doc = Document(
                user_id=user.id,
                collection_id=col.id,
                title=spec["title"],
                original_name=spec["filename"],
                storage_key="pending",
                sha256_hash=hashlib.sha256(data).hexdigest(),
                size_bytes=len(data),
                tags=list(spec["tags"]),
            )
            db.add(doc)
            db.flush()
            key = f"{user.id}/{doc.id}.pdf"
            doc.storage_key = key
            storage.save(key, data)
            saved_keys.append(key)
            docs[spec["key"]] = doc
        db.commit()
    except Exception:
        db.rollback()
        for key in saved_keys:
            try:
                storage.delete(key)
            except Exception:
                logger.warning("Failed to clean up demo file '%s' after seed failure", key, exc_info=True)
        raise

    for doc in docs.values():
        ingestion_manager.enqueue(doc.id, sync=True)

    db.expire_all()
    docs = {key: db.get(Document, doc.id) for key, doc in docs.items()}
    ready = {key: doc for key, doc in docs.items() if doc is not None and doc.status == "ready"}
    logger.info("Seeded %d/%d demo PDFs as ready", len(ready), len(docs))

    summary: dict[str, Any] = {"created": True, "documents_ready": len(ready), "conversations": 0, "saved": 0}
    with _SEED_SETTINGS_LOCK:
        old_delay = settings.local_stream_delay_ms
        settings.local_stream_delay_ms = 0
        try:
            for spec in SEED_CONVERSATIONS:
                if spec["scope_mode"] == "selected" and not all(k in ready for k in spec.get("documents", [])):
                    continue
                if spec["scope_mode"] == "collection" and "Finance" not in collections:
                    continue
                when = utcnow() - spec["ago"]
                conv = Conversation(
                    user_id=user.id,
                    title="New Chat",
                    scope_mode=spec["scope_mode"],
                    collection_id=collections[spec["collection"]].id if spec["scope_mode"] == "collection" else None,
                    is_pinned=bool(spec.get("pin")),
                    last_msg_at=when,
                    created_at=when,
                    updated_at=when,
                )
                db.add(conv)
                db.flush()
                if spec["scope_mode"] == "selected":
                    for key in spec.get("documents", []):
                        if key in ready:
                            db.add(ConversationDocument(conversation_id=conv.id, document_id=ready[key].id))
                db.commit()

                events = list(
                    stream_rag_response(conversation_id=conv.id, user_id=user.id, content=spec["question"])
                )
                done_payload = next((data for name, data in reversed(events) if name == "done"), None)
                if done_payload is None:
                    logger.warning("Demo conversation %s did not complete: %s", spec["key"], [e[0] for e in events])
                    continue
                summary["conversations"] += 1

                db.expire_all()
                conv_row = db.get(Conversation, conv.id)
                assistant = db.get(Message, done_payload["message_id"])
                if conv_row is not None:
                    conv_row.title = spec["title"]
                    conv_row.last_msg_at = when
                    conv_row.updated_at = when
                    user_msg = db.scalar(
                        select(Message)
                        .where(Message.conversation_id == conv.id, Message.role == "user")
                        .order_by(Message.created_at.asc())
                    )
                    if user_msg is not None:
                        user_msg.created_at = when - timedelta(seconds=20)
                    if assistant is not None:
                        assistant.created_at = when
                        if spec.get("feedback"):
                            assistant.feedback = spec["feedback"]
                    db.commit()
                if spec.get("save") and assistant is not None:
                    citations = [
                        {
                            "num": c.citation_num,
                            "citation_num": c.citation_num,
                            "chunk_id": c.chunk_id,
                            "document_id": c.document_id,
                            "document_name": c.document_name,
                            "page": c.page_number,
                            "page_number": c.page_number,
                            "section": c.section_title,
                            "snippet": c.snippet,
                            "score": c.score,
                        }
                        for c in assistant.citations
                    ]
                    note = SavedNote(
                        user_id=user.id,
                        message_id=assistant.id,
                        conversation_id=conv.id,
                        title=spec["title"],
                        content=assistant.content,
                        citations_json=citations,
                        tags=list(spec.get("tags", [])),
                        created_at=when,
                        updated_at=when,
                    )
                    db.add(note)
                    db.commit()
                    summary["saved"] += 1
        finally:
            settings.local_stream_delay_ms = old_delay
    return summary


def seed_demo(*, force: bool = False, reset: bool = False) -> dict[str, Any]:
    """Create the demo account, sample PDFs, collections, chats and saved answers.

    ``reset=True`` removes an existing demo account (and its uploaded files) first so the
    demo always starts from a clean, well-known state.
    """
    settings = get_settings()
    if settings.is_production and not force:
        return {"created": False, "reason": "Refusing to seed demo data in production."}
    with session_scope() as db:
        return _run_seed(db, reset=reset)


def seed_admin(
    *,
    email: str,
    full_name: str,
    password: str,
    role: str = "admin",
) -> dict[str, Any]:
    """Dev-only helper to seed a staff account. Never runs when ENVIRONMENT=production."""
    settings = get_settings()
    if settings.is_production:
        return {"created": False, "reason": "Refusing to seed an admin account in production."}
    from app.models import USER_ROLES
    from app.schemas import Preferences, _validate_password

    normalized = (email or "").strip().lower()
    if not _EMAIL_RE.match(normalized):
        raise ValueError("A valid email is required.")
    if role not in USER_ROLES:
        raise ValueError(f"Role must be one of: {', '.join(USER_ROLES)}.")
    _validate_password(password)
    with session_scope() as db:
        existing = db.scalar(select(User).where(User.email == normalized))
        if existing is not None:
            return {"created": False, "reason": "An account with that email already exists.", "id": existing.id}
        user = User(
            email=normalized,
            password_hash=hash_password(password),
            full_name=" ".join(full_name.split())[:160] or "Seed Admin",
            email_verified=True,
            preferences=Preferences().model_dump(),
            storage_quota_b=settings.default_storage_quota_bytes,
            role=role,
            status="active",
            plan_tier="free",
        )
        db.add(user)
        db.flush()
        return {"created": True, "id": user.id, "email": user.email, "role": user.role}


def main() -> None:  # pragma: no cover - CLI helper
    parser = argparse.ArgumentParser(description="Seed demo data for PDF Chatbot (RAG).")
    parser.add_argument("--reset", action="store_true", help="Delete and rebuild the existing demo account.")
    parser.add_argument("--force", action="store_true", help="Allow seeding when ENVIRONMENT=production.")
    parser.add_argument(
        "--with-admin",
        action="store_true",
        help="Also seed a dev admin from PDFCHAT_SEED_ADMIN_EMAIL / PDFCHAT_SEED_ADMIN_PASSWORD.",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    init_db()
    result = seed_demo(force=args.force, reset=args.reset)
    print(result)
    if args.with_admin:
        import os

        email = os.environ.get("PDFCHAT_SEED_ADMIN_EMAIL", "")
        password = os.environ.get("PDFCHAT_SEED_ADMIN_PASSWORD", "")
        if not email or not password:
            print("Skipping admin seed: set PDFCHAT_SEED_ADMIN_EMAIL and PDFCHAT_SEED_ADMIN_PASSWORD.")
            return
        admin_result = seed_admin(
            email=email,
            full_name=os.environ.get("PDFCHAT_SEED_ADMIN_NAME", "Seed Admin"),
            password=password,
            role=os.environ.get("PDFCHAT_SEED_ADMIN_ROLE", "admin"),
        )
        print(admin_result)


if __name__ == "__main__":  # pragma: no cover
    main()
