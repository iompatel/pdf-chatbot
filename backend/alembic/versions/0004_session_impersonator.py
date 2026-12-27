"""Add session impersonator marker and backfill nullable starter questions.

Revision ID: 0004_session_impersonator
Revises: 0003_platform_features
Create Date: 2026-12-24
"""

from __future__ import annotations

from alembic import context, op
import sqlalchemy as sa

revision = "0004_session_impersonator"
down_revision = "0003_platform_features"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if context.is_offline_mode():
        op.add_column("sessions", sa.Column("impersonator_id", sa.String(length=36), nullable=True))
        op.execute("UPDATE documents SET starter_questions = '[]' WHERE starter_questions IS NULL")
        return
    inspector = sa.inspect(op.get_bind())
    session_cols = {c["name"] for c in inspector.get_columns("sessions")}
    if "impersonator_id" not in session_cols:
        op.add_column("sessions", sa.Column("impersonator_id", sa.String(length=36), nullable=True))
    op.execute("UPDATE documents SET starter_questions = '[]' WHERE starter_questions IS NULL")


def downgrade() -> None:
    if context.is_offline_mode():
        if op.get_bind().dialect.name == "sqlite":
            op.drop_column("sessions", "impersonator_id")
        else:
            with op.batch_alter_table("sessions") as batch:
                batch.drop_column("impersonator_id")
        return
    inspector = sa.inspect(op.get_bind())
    session_cols = {c["name"] for c in inspector.get_columns("sessions")}
    if "impersonator_id" in session_cols:
        with op.batch_alter_table("sessions") as batch:
            batch.drop_column("impersonator_id")
