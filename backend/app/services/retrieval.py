from __future__ import annotations

import copy
import math
import re
import threading
import time
from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Float, func, literal_column, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.observability import observe_operation
from app.models import Document, DocumentChunk, Workspace, WorkspaceMember
from app.services.access import accessible_documents_clause
from app.services.embeddings import cosine_similarity, get_embedder
from app.services.text import _expand_quarters, content_terms, query_terms, split_sentences, tokenize, truncate


@dataclass
class RetrievedChunk:
    chunk_id: str
    document_id: str
    document_name: str
    document_title: str
    page_number: int
    section_title: str | None
    content: str
    chunk_index: int = 0
    extra_content: str = ""
    snippet: str = ""
    dense_score: float = 0.0
    keyword_score: float = 0.0
    rrf_score: float = 0.0
    score: float = 0.0
    coverage: float = 0.0
    dense_rank: int | None = None
    keyword_rank: int | None = None
    bbox_json: dict | None = None
    rerank_score: float | None = None

    def as_source(self, num: int) -> dict:
        return {
            "num": num,
            "chunk_id": self.chunk_id,
            "document_id": self.document_id,
            "document_name": self.document_name,
            "document_title": self.document_title,
            "page": self.page_number,
            "section": self.section_title,
            "snippet": self.snippet,
            "score": round(self.score, 5),
            "bbox_json": self.bbox_json,
        }


@dataclass
class RetrievalResult:
    chunks: list[RetrievedChunk] = field(default_factory=list)
    sufficient_evidence: bool = False
    best_dense: float = 0.0
    best_keyword: float = 0.0
    keyword_hit: bool = False
    best_coverage: float = 0.0
    terms: list[str] = field(default_factory=list)


_RETRIEVAL_CACHE_MAX = 256
_retrieval_cache_lock = threading.Lock()
_retrieval_cache: OrderedDict[tuple, tuple[float, RetrievalResult]] = OrderedDict()
_retrieval_user_versions: dict[str, int] = {}


def invalidate_retrieval_cache(user_id: str | None = None) -> None:
    """Invalidate cached hybrid retrieval results after document/chunk mutations."""
    with _retrieval_cache_lock:
        if user_id is None:
            _retrieval_cache.clear()
            _retrieval_user_versions.clear()
            return
        _retrieval_user_versions[user_id] = _retrieval_user_versions.get(user_id, 0) + 1
        stale = [k for k in _retrieval_cache if k[0] == user_id]
        for k in stale:
            _retrieval_cache.pop(k, None)


def invalidate_retrieval_cache_for_users(user_ids: Any) -> None:
    for uid in {str(uid) for uid in user_ids if uid}:
        invalidate_retrieval_cache(uid)


def workspace_member_user_ids(db: Session, workspace_ids: Any) -> set[str]:
    ids = [wid for wid in {str(w) for w in workspace_ids if w}]
    if not ids:
        return set()
    users = set(db.scalars(select(WorkspaceMember.user_id).where(WorkspaceMember.workspace_id.in_(ids))).all())
    users.update(db.scalars(select(Workspace.owner_id).where(Workspace.id.in_(ids))).all())
    return {str(uid) for uid in users if uid}


def invalidate_retrieval_cache_for_workspace(
    db: Session, workspace_ids: Any, *, extra_user_ids: Any = ()
) -> None:
    invalidate_retrieval_cache_for_users(workspace_member_user_ids(db, workspace_ids) | set(extra_user_ids))


def _cached_docs_are_accessible(db: Session, user_id: str, doc_ids: list[str]) -> bool:
    rows = db.execute(
        select(Document.id).where(
            Document.id.in_(doc_ids),
            Document.status == "ready",
            accessible_documents_clause(user_id),
        )
    ).all()
    return {row[0] for row in rows} == set(doc_ids)


def _clone_result(result: RetrievalResult) -> RetrievalResult:
    return RetrievalResult(
        chunks=[copy.copy(c) for c in result.chunks],
        sufficient_evidence=result.sufficient_evidence,
        best_dense=result.best_dense,
        best_keyword=result.best_keyword,
        keyword_hit=result.keyword_hit,
        best_coverage=result.best_coverage,
        terms=list(result.terms),
    )


def _searchable_text(content: str) -> str:
    # Remove markdown table delimiter noise so BM25 focuses on real tokens.
    return re.sub(r"\|\s*-{3,}\s*", " ", content or "")


def _bm25_scores(
    texts: dict[str, str],
    terms: list[str],
    top_k: int,
    *,
    pretokenized: dict[str, list[str]] | None = None,
) -> list[tuple[str, float]]:
    if not terms or not texts:
        return []
    tokenized = (
        pretokenized
        if pretokenized is not None
        else {cid: tokenize(_searchable_text(text)) for cid, text in texts.items()}
    )
    n_docs = len(tokenized)
    if n_docs == 0:
        return []
    query_unique = list(dict.fromkeys(terms))
    query_term_set = set(query_unique)
    avgdl = sum(len(t) for t in tokenized.values()) / max(1, n_docs)
    df: Counter[str] = Counter()
    tfs: dict[str, Counter[str]] = {}
    doc_lens: dict[str, int] = {}
    for cid, tokens in tokenized.items():
        doc_lens[cid] = len(tokens)
        tf = Counter(tokens)
        tfs[cid] = tf
        for term in query_term_set:
            if tf.get(term, 0) > 0:
                df[term] += 1
    k1, b = 1.5, 0.75
    scored: list[tuple[str, float]] = []
    idfs = {
        term: math.log(1 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
        for term in query_unique
    }
    inv_avgdl = 1.0 / max(1.0, avgdl)
    for cid, tf in tfs.items():
        dl = doc_lens[cid]
        if dl == 0:
            continue
        score = 0.0
        k1_norm = k1 * (1 - b + b * dl * inv_avgdl)
        for term in query_unique:
            f = tf.get(term, 0)
            if not f:
                continue
            score += idfs[term] * (f * (k1 + 1) / (f + k1_norm))
        if score > 0:
            scored.append((cid, score))
    scored.sort(key=lambda item: item[1], reverse=True)
    return scored[:top_k]


def _dense_local(
    chunks: list[tuple[str, list[float] | None, str | None]],
    query_vector: list[float],
    active_model: str,
    top_k: int,
) -> list[tuple[str, float]]:
    scored: list[tuple[str, float]] = []
    for cid, embedding, model_id in chunks:
        if embedding is None or model_id != active_model:
            continue
        scored.append((cid, cosine_similarity(query_vector, embedding)))
    scored.sort(key=lambda item: item[1], reverse=True)
    return scored[:top_k]


def best_snippet(
    content: str, query: str, limit: int = 300, *, q_terms: set[str] | None = None
) -> str:
    """Pick the most query-relevant sentence(s) as the verbatim citation snippet."""
    plain = re.sub(r"\n{2,}", "\n", content or "").strip()
    if not plain:
        return ""
    plain = re.sub(r"\|?\s*:?-{3,}:?\s*\|?", " ", plain)
    plain = re.sub(r"\s*\|\s*", " · ", plain)
    plain = re.sub(r"[ \t]+", " ", plain)
    q_terms = query_terms(query) if q_terms is None else q_terms
    sentences = split_sentences(plain) or [plain]
    best_idx = 0
    best_score = -1.0
    best_density = -1.0
    for idx, sentence in enumerate(sentences):
        s_terms = content_terms(sentence)
        overlap = len(q_terms & s_terms)
        density = overlap / max(1, len(s_terms) ** 0.5)
        if overlap > best_score or (overlap == best_score and density > best_density):
            best_score, best_density, best_idx = overlap, density, idx
    chosen = sentences[best_idx]
    if best_score <= 0 and len(chosen) < 80 and best_idx + 1 < len(sentences):
        chosen = f"{chosen} {sentences[best_idx + 1]}"
    return truncate(chosen, limit)


def _set_jaccard(ta: set[str], tb: set[str]) -> float:
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / max(1, len(ta | tb))


def _mmr_order(chunks: list[RetrievedChunk], lam: float) -> list[RetrievedChunk]:
    """Maximal Marginal Relevance ordering: trade relevance for less redundant content."""
    remaining = list(chunks)
    token_sets = {c.chunk_id: set(tokenize(c.content)) for c in remaining}
    ordered: list[RetrievedChunk] = []
    chosen_sets: list[set[str]] = []
    max_score = max((c.score for c in remaining), default=1.0) or 1.0
    while remaining:
        best_idx = 0
        best_val = float("-inf")
        for idx, candidate in enumerate(remaining):
            cand_tokens = token_sets[candidate.chunk_id]
            redundancy = max(
                (_set_jaccard(cand_tokens, chosen_tokens) for chosen_tokens in chosen_sets),
                default=0.0,
            )
            value = lam * (candidate.score / max_score) - (1.0 - lam) * redundancy
            if value > best_val:
                best_val, best_idx = value, idx
        picked = remaining.pop(best_idx)
        ordered.append(picked)
        chosen_sets.append(token_sets[picked.chunk_id])
    return ordered


def _fuse(
    dense: list[tuple[str, float]],
    keyword: list[tuple[str, float]],
    chunks_by_id: dict[str, RetrievedChunk],
    rrf_k: int,
    top_n: int,
    max_per_doc: int,
    *,
    query: str = "",
    mmr_lambda: float = 1.0,
    table_boost: float = 1.0,
) -> list[RetrievedChunk]:
    dense_rank = {cid: idx + 1 for idx, (cid, _) in enumerate(dense)}
    keyword_rank = {cid: idx + 1 for idx, (cid, _) in enumerate(keyword)}
    dense_score = dict(dense)
    keyword_score = dict(keyword)

    fused: list[RetrievedChunk] = []
    for cid in set(dense_rank) | set(keyword_rank):
        chunk = chunks_by_id.get(cid)
        if chunk is None:
            continue
        score = 0.0
        if cid in dense_rank:
            score += 1.0 / (rrf_k + dense_rank[cid])
        if cid in keyword_rank:
            score += 1.0 / (rrf_k + keyword_rank[cid])
        chunk.rrf_score = score
        chunk.dense_score = dense_score.get(cid, 0.0)
        chunk.keyword_score = keyword_score.get(cid, 0.0)
        chunk.dense_rank = dense_rank.get(cid)
        chunk.keyword_rank = keyword_rank.get(cid)
        fused.append(chunk)

    # Light heuristic rerank: reward agreement between both retrievers and exact term coverage.
    numeric_query = bool(
        re.search(
            r"\d|\b(?:budget|cost|price|rate|percent|percentage|revenue|total|how\s+much|how\s+many)\b",
            query or "",
            re.I,
        )
    )
    for chunk in fused:
        dual_bonus = 1.08 if (chunk.dense_rank and chunk.keyword_rank) else 1.0
        score = chunk.rrf_score * dual_bonus * (1 + 0.25 * chunk.coverage)
        if table_boost > 1.0 and numeric_query and chunk.content.lstrip().startswith("|") and "\n|" in chunk.content:
            score *= table_boost
        chunk.score = score
    fused.sort(key=lambda c: (c.score, c.coverage, c.dense_score), reverse=True)
    if mmr_lambda < 0.999 and len(fused) > 1:
        fused = _mmr_order(fused, max(0.0, mmr_lambda))

    # Multi-PDF diversity cap first; then backfill if fewer than top_n results.
    doc_ids = {c.document_id for c in fused}
    cap = top_n if len(doc_ids) <= 1 else max(1, max_per_doc)
    selected: list[RetrievedChunk] = []
    overflow: list[RetrievedChunk] = []
    per_doc: Counter[str] = Counter()
    for chunk in fused:
        if per_doc[chunk.document_id] < cap:
            selected.append(chunk)
            per_doc[chunk.document_id] += 1
            if len(selected) >= top_n:
                break
        else:
            overflow.append(chunk)
    if len(selected) < top_n:
        selected.extend(overflow[: top_n - len(selected)])
    if mmr_lambda >= 0.999:
        selected.sort(key=lambda c: c.score, reverse=True)
    return selected


def _intent_sampling(rows, doc_ids: list[str], top_n: int, rrf_k: int) -> list[RetrievedChunk]:
    """Pick representative chunks from each document (evenly spread through the file)."""
    grouped: dict[str, list] = {doc_id: [] for doc_id in doc_ids}
    for row in rows:
        grouped.setdefault(row.document_id, []).append(row)
    available = [doc_id for doc_id in doc_ids if grouped.get(doc_id)]
    if not available:
        return []
    if len(available) <= top_n:
        base_quota, remainder = divmod(top_n, len(available))
        targets = [
            (doc_id, base_quota + (1 if pos < remainder else 0))
            for pos, doc_id in enumerate(available)
        ]
    else:
        # More documents than slots: spread the budget across the whole document list
        # so later documents are not silently dropped.
        step = len(available) / top_n
        positions = sorted({min(len(available) - 1, int(i * step)) for i in range(top_n)})
        targets = [(available[pos], 1) for pos in positions]
    picked: list[RetrievedChunk] = []
    rank = 0
    for doc_id, want in targets:
        doc_rows = sorted(
            grouped[doc_id],
            key=lambda r: (r.page_number, int(getattr(r, "chunk_index", 0) or 0), r.id),
        )
        if len(doc_rows) <= want:
            selected = doc_rows
        elif want == 1:
            selected = [doc_rows[0]]
        else:
            indices = sorted({round(i * (len(doc_rows) - 1) / (want - 1)) for i in range(want)})
            selected = [doc_rows[i] for i in indices]
        for row in selected:
            rank += 1
            score = 1.0 / (rrf_k + rank)
            picked.append(
                RetrievedChunk(
                    chunk_id=row.id,
                    document_id=row.document_id,
                    document_name=row.original_name,
                    document_title=row.title,
                    page_number=row.page_number,
                    section_title=row.section_title,
                    content=row.content,
                    chunk_index=int(getattr(row, "chunk_index", 0) or 0),
                    snippet=best_snippet(row.content, ""),
                    dense_score=0.0,
                    keyword_score=0.0,
                    rrf_score=score,
                    score=score,
                    coverage=0.0,
                )
            )
    return picked[:top_n]


def required_term_matches(n_terms: int, min_fraction: float, min_matches: int) -> int:
    """How many distinct query content terms must be supported to answer honestly.

    - single-term queries: that term must appear;
    - two-term queries: both terms (or strong semantic similarity) are expected;
    - longer queries: at least `min_matches` terms and `min_fraction` of the query terms.
    """
    if n_terms <= 0:
        return 0
    if n_terms == 1:
        return 1
    if n_terms == 2:
        return 2
    return min(n_terms, max(min_matches, math.ceil(n_terms * min_fraction)))


def retrieve(
    db: Session,
    *,
    user_id: str,
    query: str,
    document_ids: list[str],
    top_n: int | None = None,
) -> RetrievalResult:
    settings = get_settings()
    doc_ids = list(dict.fromkeys(document_ids))
    terms = tokenize(query)
    content_q_terms = query_terms(query)
    if not doc_ids:
        return RetrievalResult(terms=terms)

    embedder = get_embedder()
    active_model = embedder.model_id
    top_n = top_n or settings.rerank_top_n
    cache_ttl = max(0.0, float(getattr(settings, "retrieval_cache_ttl_s", 45.0) or 0.0))
    rerank_on = bool(getattr(settings, "reranker_enabled", False))
    cache_key: tuple | None = None
    cached_entry: tuple[float, RetrievalResult] | None = None
    if cache_ttl > 0:
        with _retrieval_cache_lock:
            u_ver = _retrieval_user_versions.get(user_id, 0)
            cache_key = (
                user_id,
                u_ver,
                " ".join(query.strip().lower().split()),
                tuple(sorted(doc_ids)),
                int(top_n),
                active_model,
                str(getattr(settings, "embedding_mode", "") or ""),
                rerank_on,
                float(getattr(settings, "retrieval_mmr_lambda", 1.0) or 1.0),
                float(getattr(settings, "table_boost", 1.0) or 1.0),
                float(getattr(settings, "min_evidence_score", 0.0) or 0.0),
            )
            entry = _retrieval_cache.get(cache_key)
            if entry is not None and entry[0] > time.monotonic():
                _retrieval_cache.move_to_end(cache_key)
                cached_entry = entry
            elif entry is not None:
                _retrieval_cache.pop(cache_key, None)
    if cached_entry is not None:
        # Re-check document access before trusting a cache hit (revoked workspace membership,
        # deleted or unready documents must not keep serving cached chunk text).
        if _cached_docs_are_accessible(db, user_id, doc_ids):
            observe_operation("retrieval.cache_hit", 0.0, "ok")
            return _clone_result(cached_entry[1])
        with _retrieval_cache_lock:
            if _retrieval_cache.get(cache_key) is cached_entry:
                _retrieval_cache.pop(cache_key, None)

    query_vector = embedder.embed_query(query) if content_q_terms else None

    pg_columns = (
        DocumentChunk.id,
        DocumentChunk.document_id,
        DocumentChunk.chunk_index,
        DocumentChunk.page_number,
        DocumentChunk.section_title,
        DocumentChunk.content,
        DocumentChunk.embedding_model,
        DocumentChunk.bbox_json,
        Document.original_name,
        Document.title,
    )
    # On SQLite/local mode omit bbox_json during the full scan and load it only for final top_n.
    sqlite_columns = (
        DocumentChunk.id,
        DocumentChunk.document_id,
        DocumentChunk.chunk_index,
        DocumentChunk.page_number,
        DocumentChunk.section_title,
        DocumentChunk.content,
        DocumentChunk.embedding_model,
        DocumentChunk.embedding,
        Document.original_name,
        Document.title,
    )
    base_query = (
        select(*(pg_columns if settings.is_postgres else sqlite_columns))
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(
            accessible_documents_clause(user_id),
            Document.status == "ready",
            DocumentChunk.document_id.in_(doc_ids),
        )
    )

    dense: list[tuple[str, float]] = []
    keyword: list[tuple[str, float]] = []
    if settings.is_postgres:
        if content_q_terms and query_vector is not None:
            distance = DocumentChunk.embedding.op("<=>", return_type=Float)(query_vector)
            dense_stmt = (
                select(DocumentChunk.id, (1 - distance).label("score"))
                .join(Document, Document.id == DocumentChunk.document_id)
                .where(
                    accessible_documents_clause(user_id),
                    Document.status == "ready",
                    DocumentChunk.document_id.in_(doc_ids),
                    DocumentChunk.embedding_model == active_model,
                    DocumentChunk.embedding.is_not(None),
                )
                .order_by(distance.asc())
                .limit(settings.dense_top_k)
            )
            dense = [(r.id, float(r.score)) for r in db.execute(dense_stmt).all()]

            safe_terms = list(
                dict.fromkeys(
                    cleaned
                    for raw in terms
                    if (cleaned := re.sub(r"[^A-Za-z0-9]+", "", raw))
                )
            )
            if safe_terms:
                query_ts = func.to_tsquery("english", " | ".join(safe_terms))
            else:
                query_ts = func.plainto_tsquery("english", query)
            # Use SQL literals so PostgreSQL can match idx_chunks_tsv_section_gin directly.
            searchable = (
                func.coalesce(DocumentChunk.section_title, literal_column("''"))
                .op("||")(literal_column("' '"))
                .op("||")(DocumentChunk.content)
            )
            tsv = func.to_tsvector(literal_column("'english'"), searchable)
            kw_stmt = (
                select(DocumentChunk.id, func.ts_rank_cd(tsv, query_ts).label("score"))
                .join(Document, Document.id == DocumentChunk.document_id)
                .where(
                    accessible_documents_clause(user_id),
                    Document.status == "ready",
                    DocumentChunk.document_id.in_(doc_ids),
                    tsv.op("@@")(query_ts),
                )
                .order_by(func.ts_rank_cd(tsv, query_ts).desc())
                .limit(settings.keyword_top_k)
            )
            keyword = [(r.id, float(r.score)) for r in db.execute(kw_stmt).all() if float(r.score) > 0]
            candidate_ids = {cid for cid, _ in dense} | {cid for cid, _ in keyword}
            if not candidate_ids:
                return RetrievalResult(terms=terms, sufficient_evidence=False)
            rows = db.execute(base_query.where(DocumentChunk.id.in_(candidate_ids))).all()
        else:
            rows = db.execute(base_query).all()
    else:
        rows = db.execute(base_query).all()
    if not rows:
        return RetrievalResult(terms=terms, sufficient_evidence=False)

    if not content_q_terms:
        # Pure meta-instructions ("Summarize the selected documents", "Compare them"):
        # sample chunks evenly across every scoped document instead of ranking by filler words.
        chunks = _intent_sampling(rows, doc_ids, top_n, settings.rrf_k)
        return RetrievalResult(chunks=chunks, sufficient_evidence=bool(chunks), terms=[])

    chunks_by_id: dict[str, RetrievedChunk] = {}
    if settings.is_postgres:
        for row in rows:
            chunk = RetrievedChunk(
                chunk_id=row.id,
                document_id=row.document_id,
                document_name=row.original_name,
                document_title=row.title,
                page_number=row.page_number,
                section_title=row.section_title,
                content=row.content,
                chunk_index=int(row.chunk_index or 0),
                bbox_json=row.bbox_json,
            )
            chunk.coverage = (
                len(content_q_terms & content_terms(row.content)) / max(1, len(content_q_terms))
                if content_q_terms
                else 0.0
            )
            chunks_by_id[row.id] = chunk
    else:
        # Tokenize once per chunk and reuse tokens across BM25 and candidate coverage.
        rows_by_id = {row.id: row for row in rows}
        texts = {row.id: row.content for row in rows}
        pretokenized = {row.id: tokenize(_searchable_text(row.content)) for row in rows}
        local_vecs = [(row.id, row.embedding, row.embedding_model) for row in rows]
        dense = _dense_local(local_vecs, query_vector or [], active_model, settings.dense_top_k)
        keyword = _bm25_scores(texts, terms, settings.keyword_top_k, pretokenized=pretokenized)
        candidate_ids = {cid for cid, _ in dense} | {cid for cid, _ in keyword}
        q_term_count = max(1, len(content_q_terms))
        for cid in candidate_ids:
            row = rows_by_id.get(cid)
            if row is None:
                continue
            chunk = RetrievedChunk(
                chunk_id=row.id,
                document_id=row.document_id,
                document_name=row.original_name,
                document_title=row.title,
                page_number=row.page_number,
                section_title=row.section_title,
                content=row.content,
                chunk_index=int(row.chunk_index or 0),
            )
            chunk_terms = _expand_quarters(set(pretokenized.get(cid, ())))
            chunk.coverage = len(content_q_terms & chunk_terms) / q_term_count if content_q_terms else 0.0
            chunks_by_id[row.id] = chunk

    # If the embedding provider/model changed, dense search may be empty while keyword search
    # still works. This keeps documents usable until the user re-indexes them.
    started = time.perf_counter()
    rerank_on = bool(getattr(settings, "reranker_enabled", False))
    candidate_n = top_n
    if rerank_on:
        # Rerank a wider fused pool so the cross-encoder can promote candidates beyond top_n.
        candidate_n = max(top_n, min(top_n * 2, settings.dense_top_k + settings.keyword_top_k))
    fused = _fuse(
        dense,
        keyword,
        chunks_by_id,
        rrf_k=settings.rrf_k,
        top_n=candidate_n,
        max_per_doc=settings.max_chunks_per_doc,
        query=query,
        mmr_lambda=float(getattr(settings, "retrieval_mmr_lambda", 1.0) or 1.0),
        table_boost=float(getattr(settings, "table_boost", 1.0) or 1.0),
    )
    if rerank_on and fused:
        from app.services.reranker import rerank_chunks

        fused = rerank_chunks(query, fused, top_n=top_n)
    else:
        fused = fused[:top_n]
    observe_operation("retrieval.retrieve", time.perf_counter() - started, "ok")
    if not settings.is_postgres and fused:
        bbox_rows = db.execute(
            select(DocumentChunk.id, DocumentChunk.bbox_json).where(
                DocumentChunk.id.in_([c.chunk_id for c in fused])
            )
        ).all()
        bbox_by_id = {row.id: row.bbox_json for row in bbox_rows}
        for chunk in fused:
            chunk.bbox_json = bbox_by_id.get(chunk.chunk_id)
    for chunk in fused:
        chunk.snippet = best_snippet(chunk.content, query, q_terms=content_q_terms)

    best_dense = max((c.dense_score for c in fused), default=0.0)
    best_keyword = max((c.keyword_score for c in fused), default=0.0)
    best_coverage = max((c.coverage for c in fused), default=0.0)
    keyword_hit = any(c.keyword_rank is not None for c in fused)

    n_terms = len(content_q_terms)
    required = required_term_matches(n_terms, settings.min_keyword_coverage, settings.min_evidence_matches)
    matched_best = int(best_coverage * n_terms + 0.5)
    # Evidence may legitimately be spread across the top passages, so also score the union
    # of query terms covered by the best few chunks.
    union_terms: set[str] = set()
    for chunk in fused[:4]:
        union_terms |= content_q_terms & content_terms(chunk.content)
    matched_union = len(union_terms)

    dense_threshold = float(settings.min_evidence_score)
    strong_dense = best_dense >= dense_threshold
    if settings.embedding_mode == "local":
        # The local embedder is lexical; a dense score without any shared term is hash noise.
        dense_support = strong_dense and matched_union >= 1
    else:
        dense_support = strong_dense
    keyword_support = keyword_hit and (matched_best >= required or matched_union >= required)
    sufficient = bool(fused) and (keyword_support or dense_support)

    result = RetrievalResult(
        chunks=fused,
        sufficient_evidence=sufficient,
        best_dense=best_dense,
        best_keyword=best_keyword,
        keyword_hit=keyword_hit,
        best_coverage=best_coverage,
        terms=terms,
    )
    if cache_key is not None and cache_ttl > 0:
        with _retrieval_cache_lock:
            # Guard against races where documents changed while retrieve() ran.
            if _retrieval_user_versions.get(user_id, 0) == cache_key[1]:
                _retrieval_cache[cache_key] = (time.monotonic() + cache_ttl, _clone_result(result))
                _retrieval_cache.move_to_end(cache_key)
                while len(_retrieval_cache) > _RETRIEVAL_CACHE_MAX:
                    _retrieval_cache.popitem(last=False)
    return result


def retrieve_diagnostics(
    db: Session,
    *,
    user_id: str,
    query: str,
    document_ids: list[str],
    top_n: int | None = None,
) -> dict:
    """Detailed retrieval explanation used by the admin RAG playground."""
    settings = get_settings()
    result = retrieve(db, user_id=user_id, query=query, document_ids=document_ids, top_n=top_n)
    return {
        "query": query,
        "sufficient_evidence": result.sufficient_evidence,
        "refusal": not result.sufficient_evidence,
        "best_dense": round(result.best_dense, 5),
        "best_keyword": round(result.best_keyword, 5),
        "best_coverage": round(result.best_coverage, 5),
        "keyword_hit": result.keyword_hit,
        "terms": result.terms,
        "union_match": result.sufficient_evidence,
        "embedding_model": get_embedder().model_id,
        "reranker": {
            "enabled": bool(settings.reranker_enabled),
            "backend": settings.reranker_backend if settings.reranker_enabled else "none",
        },
        "results": [
            {
                "chunk_id": c.chunk_id,
                "document_id": c.document_id,
                "document_name": c.document_name,
                "chunk_index": c.chunk_index,
                "page": c.page_number,
                "section": c.section_title,
                "snippet": c.snippet or truncate(c.content, 320),
                "dense_score": round(c.dense_score, 5),
                "dense_rank": c.dense_rank,
                "keyword_score": round(c.keyword_score, 5),
                "keyword_rank": c.keyword_rank,
                "rrf_score": round(c.rrf_score, 5),
                "coverage": round(c.coverage, 4),
                "score": round(c.score, 5),
                "rerank_score": c.rerank_score,
                "bbox_json": c.bbox_json,
            }
            for c in result.chunks
        ],
    }


def expand_neighbor_context(
    db: Session,
    chunks: list[RetrievedChunk],
    *,
    max_chars_per_source: int = 1200,
) -> None:
    """Attach the immediate neighbor chunks (chunk_index ± 1) to each source for generation."""
    if not chunks:
        return
    doc_ids = {c.document_id for c in chunks}
    wanted: dict[str, set[int]] = defaultdict(set)
    for chunk in chunks:
        if chunk.chunk_index > 0:
            wanted[chunk.document_id].add(chunk.chunk_index - 1)
        wanted[chunk.document_id].add(chunk.chunk_index + 1)
    all_indices = sorted({idx for indices in wanted.values() for idx in indices})
    if not all_indices:
        return
    rows = db.execute(
        select(DocumentChunk.document_id, DocumentChunk.chunk_index, DocumentChunk.content).where(
            DocumentChunk.document_id.in_(list(doc_ids)),
            DocumentChunk.chunk_index.in_(all_indices),
        )
    ).all()
    content_map = {(row.document_id, int(row.chunk_index)): (row.content or "").strip() for row in rows}
    for chunk in chunks:
        parts = [
            text
            for idx in (chunk.chunk_index - 1, chunk.chunk_index + 1)
            if (text := content_map.get((chunk.document_id, idx)))
        ]
        if parts:
            chunk.extra_content = "\n\n".join(parts)[:max_chars_per_source]
