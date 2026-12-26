"""Track the last accepted TOTP time step per user.

Revision ID: 0006_mfa_totp_replay
Revises: 0005_qa_banks
Create Date: 2026-12-24
"""

from __future__ import annotations

from alembic import context, op
import sqlalchemy as sa

revision = "0006_mfa_totp_replay"
down_revision = "0005_qa_banks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if context.is_offline_mode():
        op.add_column("user_mfa", sa.Column("last_totp_step", sa.Integer(), nullable=True))
        return
    inspector = sa.inspect(op.get_bind())
    cols = {c["name"] for c in inspector.get_columns("user_mfa")}
    if "last_totp_step" not in cols:
        op.add_column("user_mfa", sa.Column("last_totp_step", sa.Integer(), nullable=True))


def downgrade() -> None:
    if context.is_offline_mode():
        if op.get_bind().dialect.name == "sqlite":
            op.drop_column("user_mfa", "last_totp_step")
        else:
            with op.batch_alter_table("user_mfa") as batch:
                batch.drop_column("last_totp_step")
        return
    inspector = sa.inspect(op.get_bind())
    cols = {c["name"] for c in inspector.get_columns("user_mfa")}
    if "last_totp_step" in cols:
        with op.batch_alter_table("user_mfa") as batch:
            batch.drop_column("last_totp_step")
