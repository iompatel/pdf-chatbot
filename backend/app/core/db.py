from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()

_is_sqlite = settings.database_url.startswith("sqlite")

_engine_kwargs: dict = {
    "connect_args": (
        {"check_same_thread": False, "timeout": 30}
        if _is_sqlite
        else {"connect_timeout": 10}
    ),
    "pool_pre_ping": True,
    "future": True,
}
if not _is_sqlite:
    _engine_kwargs.update(
        {
            "pool_size": settings.db_pool_size,
            "max_overflow": settings.db_max_overflow,
            "pool_recycle": settings.db_pool_recycle_s,
            "pool_timeout": 30,
        }
    )

engine = create_engine(settings.database_url, **_engine_kwargs)

if _is_sqlite:

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record):  # type: ignore[no-untyped-def]
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, class_=Session)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@contextmanager
def session_scope() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def alembic_config():
    """Build an Alembic config pointing at backend/alembic for the current database."""
    from alembic.config import Config

    api_dir = Path(__file__).resolve().parents[2]
    cfg = Config(str(api_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(api_dir / "alembic"))
    cfg.attributes["database_url"] = settings.database_url
    return cfg


def _run_migrations_unlocked(cfg) -> None:  # type: ignore[no-untyped-def]
    from alembic import command
    from alembic.runtime.migration import MigrationContext
    from sqlalchemy import inspect

    with engine.connect() as conn:
        current = MigrationContext.configure(conn).get_current_revision()
        inspector = inspect(conn)
        has_users = inspector.has_table("users")
        if has_users and current is None:
            from app import models  # noqa: F401  (register models on Base.metadata)

            existing_tables = set(inspector.get_table_names())
            all_tables_match = set(Base.metadata.tables).issubset(existing_tables)
            all_columns_match = all_tables_match
            all_indexes_match = all_tables_match
            if all_columns_match:
                for table_name, table in Base.metadata.tables.items():
                    existing_columns = {c["name"] for c in inspector.get_columns(table_name)}
                    if not {c.name for c in table.columns}.issubset(existing_columns):
                        all_columns_match = False
                        break
            if all_columns_match:
                for table_name, table in Base.metadata.tables.items():
                    expected_indexes = {idx.name for idx in table.indexes if idx.name}
                    if not expected_indexes:
                        continue
                    existing_indexes = {
                        idx.get("name") for idx in inspector.get_indexes(table_name)
                    }
                    if not expected_indexes.issubset(existing_indexes):
                        all_indexes_match = False
                        break
            # A create_all database already containing the current schema is stamped at head.
            # Otherwise stamp the latest migration milestone its tables prove it reached, so
            # the remaining (idempotent) migrations upgrade partially-current schemas.
            if all_tables_match and all_columns_match and all_indexes_match:
                stamp_revision = "head"
            elif "storage_quota_custom" in {
                c["name"] for c in inspector.get_columns("users")
            }:
                stamp_revision = "0007_user_quota_override"
            elif "qa_banks" in existing_tables:
                stamp_revision = "0005_qa_banks"
            elif "workspaces" in existing_tables:
                stamp_revision = "0003_platform_features"
            elif "audit_logs" in existing_tables:
                stamp_revision = "0002_admin_core"
            else:
                stamp_revision = "0001_baseline"
            command.stamp(cfg, stamp_revision)
    command.upgrade(cfg, "head")


def run_migrations() -> None:
    """Upgrade the database to the latest Alembic revision.

    Databases created by an older release with ``create_all`` (no ``alembic_version`` table
    but existing tables) are adopted by stamping the baseline revision first.
    """
    cfg = alembic_config()
    if settings.is_postgres:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as lock_conn:
            lock_acquired = False
            try:
                lock_conn.execute(text("SELECT pg_advisory_lock(948213774)"))
                lock_acquired = True
                _run_migrations_unlocked(cfg)
            finally:
                if lock_acquired:
                    lock_conn.execute(text("SELECT pg_advisory_unlock(948213774)"))
    else:
        _run_migrations_unlocked(cfg)


def init_db() -> None:
    """Create extensions/tables/indexes. Safe to call repeatedly."""
    from app import models  # noqa: F401  (register models on Base.metadata)

    if _is_sqlite:
        # Make sure the parent directory exists before SQLite tries to open the file.
        settings.data_path.mkdir(parents=True, exist_ok=True)
        raw = settings.database_url.split("sqlite:///", 1)[-1].split("?", 1)[0]
        if raw and raw != ":memory:":
            Path(raw).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)

    if settings.is_postgres:
        with engine.begin() as conn:
            conn.execute(text('CREATE EXTENSION IF NOT EXISTS "pgcrypto"'))
            conn.execute(text('CREATE EXTENSION IF NOT EXISTS "vector"'))

    if settings.normalized_environment == "test":
        # Fast schema creation for the isolated SQLite test database.
        Base.metadata.create_all(bind=engine)
    else:
        # Production and local development evolve the schema through versioned migrations.
        run_migrations()

    if settings.is_postgres:
        with engine.begin() as conn:
            # HNSW index over the fixed-dimension vector column (pgvector >= 0.5).
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_chunks_embedding_hnsw "
                    "ON document_chunks USING hnsw (embedding vector_cosine_ops)"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_chunks_tsv_gin "
                    "ON document_chunks USING gin (to_tsvector('english', content))"
                )
            )
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS idx_chunks_tsv_section_gin "
                    "ON document_chunks USING gin "
                    "(to_tsvector('english', coalesce(section_title, '') || ' ' || content))"
                )
            )

