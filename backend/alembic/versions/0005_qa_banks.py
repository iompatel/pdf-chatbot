"""All Q&A banks and items.

Revision ID: 0005_qa_banks
Revises: 0004_session_impersonator
Create Date: 2026-12-24
"""

from __future__ import annotations

from alembic import context, op
import sqlalchemy as sa

revision = "0005_qa_banks"
down_revision = "0004_session_impersonator"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if context.is_offline_mode():
        tables: set[str] = set()
    else:
        inspector = sa.inspect(op.get_bind())
        tables = set(inspector.get_table_names())
    if "qa_banks" not in tables:
        op.create_table(
            "qa_banks",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("user_id", sa.String(length=36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("title", sa.String(length=300), nullable=False),
            sa.Column("document_ids", sa.JSON(), nullable=False),
            sa.Column("scope_label", sa.String(length=300), nullable=False, server_default=""),
            sa.Column("style", sa.String(length=32), nullable=False, server_default="detailed"),
            sa.Column("total_pages", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("total_items", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("is_pinned", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_qa_banks_user_id", "qa_banks", ["user_id"])
    if "qa_items" not in tables:
        op.create_table(
            "qa_items",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("bank_id", sa.String(length=36), sa.ForeignKey("qa_banks.id", ondelete="CASCADE"), nullable=False),
            sa.Column("user_id", sa.String(length=36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("document_id", sa.String(length=36), sa.ForeignKey("documents.id", ondelete="SET NULL"), nullable=True),
            sa.Column("document_name", sa.String(length=300), nullable=False, server_default=""),
            sa.Column("page_number", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("section_title", sa.String(length=300), nullable=True),
            sa.Column("question", sa.Text(), nullable=False),
            sa.Column("answer", sa.Text(), nullable=False),
            sa.Column("quote", sa.Text(), nullable=True),
            sa.Column("bookmarked", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("item_order", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_qa_items_bank_id", "qa_items", ["bank_id"])
        op.create_index("ix_qa_items_user_id", "qa_items", ["user_id"])


def downgrade() -> None:
    if context.is_offline_mode():
        op.drop_table("qa_items")
        op.drop_table("qa_banks")
        return
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    if "qa_items" in tables:
        op.drop_table("qa_items")
    if "qa_banks" in tables:
        op.drop_table("qa_banks")
