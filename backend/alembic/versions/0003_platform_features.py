"""Platform features for admin content, AI console, PDF intelligence, study suite, and sharing.

Revision ID: 0003_platform_features
Revises: 0002_admin_core
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op

revision = "0003_platform_features"
down_revision = "0002_admin_core"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "workspaces",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("slug", sa.String(80), nullable=False, unique=True),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("storage_quota_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("is_suspended", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_workspaces_owner_id", "workspaces", ["owner_id"])
    op.create_index("ix_workspaces_slug", "workspaces", ["slug"], unique=True)

    # Existing-table extensions (batch mode keeps SQLite compatible with FK columns)
    offline_sqlite = context.is_offline_mode() and op.get_bind().dialect.name == "sqlite"
    if offline_sqlite:
        op.add_column("collections", sa.Column("parent_id", sa.String(36), nullable=True))
        op.add_column("collections", sa.Column("is_smart", sa.Boolean(), nullable=False, server_default=sa.text("false")))
        op.add_column("collections", sa.Column("smart_rules_json", sa.JSON(), nullable=True))
        op.add_column("collections", sa.Column("workspace_id", sa.String(36), nullable=True))
    else:
        with op.batch_alter_table("collections") as batch:
            batch.add_column(sa.Column("parent_id", sa.String(36), nullable=True))
            batch.add_column(sa.Column("is_smart", sa.Boolean(), nullable=False, server_default=sa.text("false")))
            batch.add_column(sa.Column("smart_rules_json", sa.JSON(), nullable=True))
            batch.add_column(sa.Column("workspace_id", sa.String(36), nullable=True))
            batch.create_foreign_key(
                "fk_collections_parent_id", "collections", ["parent_id"], ["id"], ondelete="SET NULL"
            )
            batch.create_foreign_key(
                "fk_collections_workspace_id", "workspaces", ["workspace_id"], ["id"], ondelete="SET NULL"
            )
    op.create_index("ix_collections_parent_id", "collections", ["parent_id"])
    op.create_index("ix_collections_workspace_id", "collections", ["workspace_id"])

    if offline_sqlite:
        op.add_column("documents", sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
        op.add_column("documents", sa.Column("parent_document_id", sa.String(36), nullable=True))
        op.add_column("documents", sa.Column("is_latest", sa.Boolean(), nullable=False, server_default=sa.text("true")))
        op.add_column("documents", sa.Column("summary_text", sa.Text(), nullable=True))
        op.add_column("documents", sa.Column("insights_json", sa.JSON(), nullable=True))
        op.add_column("documents", sa.Column("starter_questions", sa.JSON(), nullable=True))
        op.add_column("documents", sa.Column("workspace_id", sa.String(36), nullable=True))
    else:
        with op.batch_alter_table("documents") as batch:
            batch.add_column(sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
            batch.add_column(sa.Column("parent_document_id", sa.String(36), nullable=True))
            batch.add_column(sa.Column("is_latest", sa.Boolean(), nullable=False, server_default=sa.text("true")))
            batch.add_column(sa.Column("summary_text", sa.Text(), nullable=True))
            batch.add_column(sa.Column("insights_json", sa.JSON(), nullable=True))
            batch.add_column(sa.Column("starter_questions", sa.JSON(), nullable=True))
            batch.add_column(sa.Column("workspace_id", sa.String(36), nullable=True))
            batch.create_foreign_key(
                "fk_documents_parent_document_id", "documents", ["parent_document_id"], ["id"], ondelete="SET NULL"
            )
            batch.create_foreign_key(
                "fk_documents_workspace_id", "workspaces", ["workspace_id"], ["id"], ondelete="SET NULL"
            )
    op.create_index("ix_documents_parent_document_id", "documents", ["parent_document_id"])
    op.create_index("ix_documents_workspace_id", "documents", ["workspace_id"])

    if offline_sqlite:
        op.add_column("conversations", sa.Column("workspace_id", sa.String(36), nullable=True))
    else:
        with op.batch_alter_table("conversations") as batch:
            batch.add_column(sa.Column("workspace_id", sa.String(36), nullable=True))
            batch.create_foreign_key(
                "fk_conversations_workspace_id", "workspaces", ["workspace_id"], ["id"], ondelete="SET NULL"
            )
    op.create_index("ix_conversations_workspace_id", "conversations", ["workspace_id"])

    if offline_sqlite:
        op.add_column("messages", sa.Column("grounding_json", sa.JSON(), nullable=True))
        op.add_column("message_citations", sa.Column("bbox_json", sa.JSON(), nullable=True))
        op.add_column("saved_notes", sa.Column("folder", sa.String(120), nullable=True))
        op.add_column("quiz_attempts", sa.Column("deadline_at", sa.DateTime(), nullable=True))
    else:
        with op.batch_alter_table("messages") as batch:
            batch.add_column(sa.Column("grounding_json", sa.JSON(), nullable=True))
        with op.batch_alter_table("message_citations") as batch:
            batch.add_column(sa.Column("bbox_json", sa.JSON(), nullable=True))
        with op.batch_alter_table("saved_notes") as batch:
            batch.add_column(sa.Column("folder", sa.String(120), nullable=True))
        with op.batch_alter_table("quiz_attempts") as batch:
            batch.add_column(sa.Column("deadline_at", sa.DateTime(), nullable=True))

    op.create_table(
        "system_settings",
        sa.Column("key", sa.String(120), primary_key=True),
        sa.Column("value_json", sa.JSON(), nullable=True),
        sa.Column("is_secret", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("category", sa.String(64), nullable=False, server_default="general"),
        sa.Column("updated_by", sa.String(36), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )

    op.create_table(
        "plans",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("slug", sa.String(64), nullable=False, unique=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("storage_quota_bytes", sa.BigInteger(), nullable=False),
        sa.Column("max_file_mb", sa.Integer(), nullable=False),
        sa.Column("max_pages", sa.Integer(), nullable=False),
        sa.Column("daily_chat_limit", sa.Integer(), nullable=False),
        sa.Column("daily_quiz_limit", sa.Integer(), nullable=False),
        sa.Column("features_json", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_plans_slug", "plans", ["slug"], unique=True)

    op.create_table(
        "feature_flags",
        sa.Column("key", sa.String(80), primary_key=True),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("rollout_pct", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("allowed_roles", sa.JSON(), nullable=False),
        sa.Column("updated_by", sa.String(36), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )

    op.create_table(
        "announcements",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False, server_default="info"),
        sa.Column("starts_at", sa.DateTime(), nullable=True),
        sa.Column("ends_at", sa.DateTime(), nullable=True),
        sa.Column("target_role", sa.String(24), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_by", sa.String(36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )

    op.create_table(
        "admin_prompt_templates",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("slug", sa.String(80), nullable=False),
        sa.Column("title", sa.String(160), nullable=False),
        sa.Column("category", sa.String(40), nullable=False, server_default="general"),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("is_global", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("updated_by", sa.String(36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_admin_prompt_templates_slug", "admin_prompt_templates", ["slug"], unique=True)

    op.create_table(
        "feedback_reviews",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("message_id", sa.String(36), sa.ForeignKey("messages.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("admin_note", sa.Text(), nullable=True),
        sa.Column("resolved_by", sa.String(36), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )

    op.create_table(
        "usage_daily",
        sa.Column("date", sa.Date(), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("messages_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("uploads_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ocr_pages", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("quizzes_generated", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("avg_latency_ms", sa.Float(), nullable=False, server_default="0"),
    )

    op.create_table(
        "flashcard_decks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("document_id", sa.String(36), sa.ForeignKey("documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_flashcard_decks_user_id", "flashcard_decks", ["user_id"])

    op.create_table(
        "flashcards",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("deck_id", sa.String(36), sa.ForeignKey("flashcard_decks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("front", sa.Text(), nullable=False),
        sa.Column("back", sa.Text(), nullable=False),
        sa.Column("document_id", sa.String(36), sa.ForeignKey("documents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("page_number", sa.Integer(), nullable=True),
        sa.Column("snippet", sa.Text(), nullable=True),
        sa.Column("interval_days", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ease_factor", sa.Float(), nullable=False, server_default="2.5"),
        sa.Column("repetitions", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_review_at", sa.DateTime(), nullable=True),
        sa.Column("last_reviewed_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_flashcards_deck_id", "flashcards", ["deck_id"])
    op.create_index("ix_flashcards_user_id", "flashcards", ["user_id"])
    op.create_index("idx_flashcards_deck_due", "flashcards", ["deck_id", "next_review_at"])

    op.create_table(
        "share_links",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("token_hash", sa.String(128), nullable=False),
        sa.Column("owner_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("resource_type", sa.String(32), nullable=False),
        sa.Column("resource_id", sa.String(36), nullable=True),
        sa.Column("payload_json", sa.JSON(), nullable=True),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("view_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_share_links_owner_id", "share_links", ["owner_id"])
    op.create_index("ix_share_links_token_hash", "share_links", ["token_hash"], unique=True)

    op.create_table(
        "workspace_members",
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("role", sa.String(16), nullable=False, server_default="viewer"),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_workspace_members_user_id", "workspace_members", ["user_id"])

    op.create_table(
        "workspace_invites",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("workspace_id", sa.String(36), sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("role", sa.String(16), nullable=False, server_default="viewer"),
        sa.Column("token_hash", sa.String(128), nullable=False),
        sa.Column("invited_by", sa.String(36), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("accepted_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_workspace_invites_workspace_id", "workspace_invites", ["workspace_id"])
    op.create_index("ix_workspace_invites_token_hash", "workspace_invites", ["token_hash"], unique=True)

    op.create_table(
        "user_mfa",
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("secret_encrypted", sa.Text(), nullable=False),
        sa.Column("recovery_codes_hashed", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )

    op.create_table(
        "email_verification_tokens",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(128), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("used_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_email_verification_tokens_user_id", "email_verification_tokens", ["user_id"])
    op.create_index("ix_email_verification_tokens_token_hash", "email_verification_tokens", ["token_hash"])

    op.create_table(
        "api_keys",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("prefix", sa.String(16), nullable=False),
        sa.Column("key_hash", sa.String(128), nullable=False, unique=True),
        sa.Column("scopes", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=True),
        sa.Column("last_used_at", sa.DateTime(), nullable=True),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_api_keys_user_id", "api_keys", ["user_id"])
    op.create_index("ix_api_keys_prefix", "api_keys", ["prefix"], unique=True)

    op.create_table(
        "webhooks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("url", sa.String(1000), nullable=False),
        sa.Column("secret_encrypted", sa.Text(), nullable=False),
        sa.Column("events", sa.JSON(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_webhooks_user_id", "webhooks", ["user_id"])

    op.create_table(
        "webhook_deliveries",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("webhook_id", sa.String(36), sa.ForeignKey("webhooks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event", sa.String(80), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("status_code", sa.Integer(), nullable=True),
        sa.Column("response_excerpt", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("success", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_webhook_deliveries_webhook_id", "webhook_deliveries", ["webhook_id"])


def downgrade() -> None:
    op.drop_index("ix_conversations_workspace_id", table_name="conversations")
    op.drop_index("ix_documents_parent_document_id", table_name="documents")
    op.drop_index("ix_documents_workspace_id", table_name="documents")
    op.drop_index("ix_collections_parent_id", table_name="collections")
    op.drop_index("ix_collections_workspace_id", table_name="collections")

    offline_sqlite = context.is_offline_mode() and op.get_bind().dialect.name == "sqlite"
    if offline_sqlite:
        op.drop_column("conversations", "workspace_id")
        for col in ("workspace_id", "starter_questions", "insights_json", "summary_text", "is_latest", "parent_document_id", "version"):
            op.drop_column("documents", col)
        for col in ("workspace_id", "smart_rules_json", "is_smart", "parent_id"):
            op.drop_column("collections", col)
        op.drop_column("quiz_attempts", "deadline_at")
        op.drop_column("saved_notes", "folder")
        op.drop_column("message_citations", "bbox_json")
        op.drop_column("messages", "grounding_json")
    else:
        with op.batch_alter_table("conversations") as batch:
            batch.drop_column("workspace_id")
        with op.batch_alter_table("documents") as batch:
            for col in ("workspace_id", "starter_questions", "insights_json", "summary_text", "is_latest", "parent_document_id", "version"):
                batch.drop_column(col)
        with op.batch_alter_table("collections") as batch:
            for col in ("workspace_id", "smart_rules_json", "is_smart", "parent_id"):
                batch.drop_column(col)
        with op.batch_alter_table("quiz_attempts") as batch:
            batch.drop_column("deadline_at")
        with op.batch_alter_table("saved_notes") as batch:
            batch.drop_column("folder")
        with op.batch_alter_table("message_citations") as batch:
            batch.drop_column("bbox_json")
        with op.batch_alter_table("messages") as batch:
            batch.drop_column("grounding_json")

    for table in (
        "webhook_deliveries",
        "webhooks",
        "api_keys",
        "email_verification_tokens",
        "user_mfa",
        "workspace_invites",
        "workspace_members",
        "share_links",
        "flashcards",
        "flashcard_decks",
        "usage_daily",
        "feedback_reviews",
        "admin_prompt_templates",
        "announcements",
        "feature_flags",
        "plans",
        "system_settings",
        "workspaces",
    ):
        op.drop_table(table)
