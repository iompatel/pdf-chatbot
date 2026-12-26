"""Track whether a user's storage quota is an explicit override.

Revision ID: 0007_user_quota_override
Revises: 0006_mfa_totp_replay
Create Date: 2026-12-26
"""

from __future__ import annotations

from alembic import context, op
import sqlalchemy as sa

revision = "0007_user_quota_override"
down_revision = "0006_mfa_totp_replay"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if context.is_offline_mode():
        cols: set[str] = set()
    else:
        inspector = sa.inspect(op.get_bind())
        cols = {c["name"] for c in inspector.get_columns("users")}
    if "storage_quota_custom" not in cols:
        op.add_column(
            "users",
            sa.Column(
                "storage_quota_custom",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        )
        # Existing explicit overrides differ from the historical 500 MB default.
        op.execute(
            "UPDATE users SET storage_quota_custom = true "
            "WHERE storage_quota_b <> 524288000 AND storage_quota_b <> 0"
        )


def downgrade() -> None:
    if context.is_offline_mode():
        if op.get_bind().dialect.name == "sqlite":
            op.drop_column("users", "storage_quota_custom")
        else:
            with op.batch_alter_table("users") as batch:
                batch.drop_column("storage_quota_custom")
        return
    inspector = sa.inspect(op.get_bind())
    cols = {c["name"] for c in inspector.get_columns("users")}
    if "storage_quota_custom" in cols:
        with op.batch_alter_table("users") as batch:
            batch.drop_column("storage_quota_custom")
