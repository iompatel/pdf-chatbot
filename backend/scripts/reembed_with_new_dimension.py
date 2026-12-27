"""Resize the pgvector embedding column after changing EMBEDDING_DIM.

Run from the backend directory (with the same environment/.env as the API):

    .venv/bin/python scripts/reembed_with_new_dimension.py --dimension 1024 --dry-run
    .venv/bin/python scripts/reembed_with_new_dimension.py --dimension 1024

The script clears stored vectors and embedding models, then prints the next step:
queue a re-index from Admin -> RAG Engine ("Reindex stale documents") or call
POST /api/v1/admin/embeddings/reindex-stale.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import text  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import engine  # noqa: E402

HNSW_INDEX = "idx_chunks_embedding_hnsw"
PGVECTOR_HNSW_MAX_DIM = 2000


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dimension",
        type=int,
        required=True,
        help="Target embedding dimension, e.g. 768, 1024, or 1536 (max 2000 for pgvector HNSW).",
    )
    parser.add_argument("--dry-run", action="store_true", help="Print SQL without executing it.")
    parser.add_argument(
        "--confirm",
        action="store_true",
        help="Confirm destructive clearing of all stored embeddings without interactive prompt.",
    )
    args = parser.parse_args(argv)
    dim = args.dimension
    if dim < 8 or dim > PGVECTOR_HNSW_MAX_DIM:
        parser.error(
            f"--dimension must be between 8 and {PGVECTOR_HNSW_MAX_DIM} (pgvector HNSW index limit)."
        )

    settings = get_settings()
    if settings.embedding_dim != dim:
        print(
            f"WARNING: EMBEDDING_DIM is {settings.embedding_dim}; set EMBEDDING_DIM={dim} "
            "in the API environment before reindexing."
        )
    if not settings.is_postgres:
        print(
            "Database is not PostgreSQL; SQLite stores vectors as JSON and needs no column migration. "
            f"Set EMBEDDING_DIM={dim} and use Admin -> RAG Engine -> 'Reindex stale documents'."
        )
        return 0

    statements = [
        f"DROP INDEX IF EXISTS {HNSW_INDEX}",
        f"ALTER TABLE document_chunks ALTER COLUMN embedding TYPE vector({dim}) USING NULL::vector({dim})",
        "UPDATE document_chunks SET embedding_model = NULL",
        "UPDATE documents SET embedding_model = NULL",
        f"CREATE INDEX IF NOT EXISTS {HNSW_INDEX} ON document_chunks USING hnsw (embedding vector_cosine_ops)",
    ]
    for statement in statements:
        print(("DRY RUN: " if args.dry_run else "") + statement)
    if args.dry_run:
        return 0

    if not args.confirm:
        print(
            "WARNING: This permanently clears ALL stored embeddings and resets embedding_model "
            "for every document. Ensure you have a database backup before proceeding."
        )
        if not sys.stdin.isatty():
            print("Aborted: pass --confirm to execute non-interactively.", file=sys.stderr)
            return 1
        answer = input("Type 'yes' to continue: ").strip().lower()
        if answer != "yes":
            print("Aborted.", file=sys.stderr)
            return 1

    with engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement))
    print(
        "Migration complete. Next: open Admin -> RAG Engine and click 'Reindex stale documents' "
        "(or POST /api/v1/admin/embeddings/reindex-stale)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
