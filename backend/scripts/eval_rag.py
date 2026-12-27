"""Evaluate retrieval quality against a golden JSONL dataset.

Usage (from backend/):

    .venv/bin/python scripts/eval_rag.py --docs ./fixtures/pdfs --dataset ./rag_eval.jsonl --k 5

Dataset lines are JSON objects:

    {"query": "What is the Helios budget?", "expected_document": "helios.pdf",
     "expected_keywords": ["42 million"], "should_refuse": false}
    {"query": "Who won the 1998 World Cup?", "should_refuse": true}

Runs against a temporary SQLite database and uses the active embedder / reranker settings,
so it is deterministic with the default local hash embedder and can be pointed at a provider
(e.g. NVIDIA NIM) through the usual environment variables.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.rag_eval import EvalCase, evaluate_retrieval, load_cases  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--docs", required=True, help="Directory containing PDF/DOCX/PPTX/XLSX/TXT/MD/CSV files.")
    parser.add_argument("--dataset", required=True, help="Golden JSONL dataset path.")
    parser.add_argument("--k", type=int, default=5, help="Number of retrieved chunks per query.")
    parser.add_argument("--min-recall", type=float, default=0.0, help="Exit non-zero when Recall@k is below this value.")
    args = parser.parse_args(argv)

    # Point the app at a scratch SQLite database BEFORE importing app.core.db / app.models.
    tmp = tempfile.TemporaryDirectory(prefix="rageqa-")
    os.environ["DATABASE_URL"] = f"sqlite:///{Path(tmp.name, 'eval.db').as_posix()}"
    os.environ["DATA_DIR"] = str(Path(tmp.name) / "data")
    os.environ["ENVIRONMENT"] = "test"
    os.environ["SECRET_KEY"] = "eval-secret-key-0123456789-0123456789"
    os.environ["INGESTION_MODE"] = "inline"
    os.environ["RATE_LIMIT_ENABLED"] = "false"

    from app.core.db import Base, SessionLocal, engine
    from app.models import Document, DocumentChunk, User
    from app.services.embeddings import get_embedder
    from app.services.ingestion import _embedding_text
    from app.services.parsers import SUPPORTED_EXTENSIONS, parse_file
    from app.services.pdf_parser import chunk_document
    from app.services.retrieval import retrieve

    docs_dir = Path(args.docs)
    if not docs_dir.is_dir():
        parser.error(f"Document directory not found: {docs_dir}")
    files = sorted(
        path
        for path in docs_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS
    )
    if not files:
        parser.error(f"No supported documents found in {docs_dir}")

    cases: list[EvalCase] = load_cases(args.dataset)
    if not cases:
        parser.error("Dataset is empty.")

    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        user = User(email="eval@local.test", full_name="Eval User", email_verified=True)
        db.add(user)
        db.flush()
        embedder = get_embedder()
        doc_ids: list[str] = []
        for path in files:
            data = path.read_bytes()
            parsed = parse_file(data, filename=path.name)
            chunks = chunk_document(parsed)
            if not chunks:
                print(f"Skipping {path.name}: no readable text", file=sys.stderr)
                continue
            doc = Document(
                user_id=user.id,
                title=path.stem,
                original_name=path.name,
                storage_key=f"eval/{path.name}",
                sha256_hash=hashlib.sha256(data).hexdigest(),
                size_bytes=len(data),
                status="ready",
                page_count=parsed.page_count,
                chunk_count=len(chunks),
                embedding_model=embedder.model_id,
            )
            db.add(doc)
            db.flush()
            texts = [
                _embedding_text(doc.title, chunk.section_title, chunk.page_number, chunk.content)
                for chunk in chunks
            ]
            vectors = embedder.embed_documents(texts)
            for chunk, vector in zip(chunks, vectors):
                db.add(
                    DocumentChunk(
                        document_id=doc.id,
                        user_id=user.id,
                        chunk_index=chunk.chunk_index,
                        page_number=chunk.page_number,
                        section_title=chunk.section_title,
                        content=chunk.content,
                        token_count=chunk.token_count,
                        bbox_json=chunk.bbox_json,
                        embedding=vector,
                        embedding_model=embedder.model_id,
                    )
                )
            doc_ids.append(doc.id)
        db.commit()

        def run(case: EvalCase) -> tuple[list, bool]:
            result = retrieve(db, user_id=user.id, query=case.query, document_ids=doc_ids, top_n=args.k)
            return result.chunks, result.sufficient_evidence

        summary = evaluate_retrieval(run, cases, k=args.k)

    summary["embedding_model"] = get_embedder().model_id
    summary["documents"] = len(doc_ids)
    print(json.dumps(summary, indent=2))
    if args.min_recall and summary["recall_at_k"] < args.min_recall:
        print(
            f"Recall@{args.k} {summary['recall_at_k']} is below threshold {args.min_recall}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
