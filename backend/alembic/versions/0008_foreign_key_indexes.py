"""Add indexes for foreign keys used by cascades and lookups.

Revision ID: 0008_fk_indexes
Revises: 0007_user_quota_override
Create Date: 2026-12-26
"""

from __future__ import annotations

from alembic import context, op
import sqlalchemy as sa

revision = "0008_fk_indexes"
down_revision = "0007_user_quota_override"
branch_labels = None
depends_on = None

_INDEXES = (
    ("conversations", "collection_id"),
    ("conversation_documents", "document_id"),
    ("message_citations", "chunk_id"),
    ("message_citations", "document_id"),
    ("saved_notes", "message_id"),
    ("flashcard_decks", "document_id"),
    ("flashcards", "document_id"),
    ("workspace_invites", "email"),
    ("workspace_invites", "invited_by"),
    ("qa_items", "document_id"),
)


def upgrade() -> None:
    if context.is_offline_mode():
        for table, column in _INDEXES:
            op.create_index(f"ix_{table}_{column}", table, [column])
        return
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for table, column in _INDEXES:
        if table not in tables:
            continue
        columns = {c["name"] for c in inspector.get_columns(table)}
        if column not in columns:
            continue
        existing = inspector.get_indexes(table)
        name = f"ix_{table}_{column}"
        if any(idx.get("name") == name or idx.get("column_names") == [column] for idx in existing):
            continue
        op.create_index(name, table, [column])


def downgrade() -> None:
    if context.is_offline_mode():
        for table, column in _INDEXES:
            op.drop_index(f"ix_{table}_{column}", table_name=table)
        return
    inspector = sa.inspect(op.get_bind())
    tables = set(inspector.get_table_names())
    for table, column in _INDEXES:
        if table not in tables:
            continue
        name = f"ix_{table}_{column}"
        if any(idx.get("name") == name for idx in inspector.get_indexes(table)):
            op.drop_index(name, table_name=table)
