"""Retrieval: cosine similarity over chunks.embedding (HNSW index, vector_cosine_ops)."""

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Chunk, Document
from rag.chunking import count_tokens
from rag.embeddings import Embedder


@dataclass(frozen=True)
class Hit:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str
    chunk_index: int
    content: str
    score: float  # cosine similarity, 1.0 = same direction
    expanded: bool = False  # included because its whole (small) document was, not by rank


def search(db: Session, query: str, embedder: Embedder, k: int = 5,
           event_id: uuid.UUID | None = None, expand_budget_tokens: int | None = None) -> list[Hit]:
    """Top-k chunks by cosine similarity.

    With `expand_budget_tokens` ("small-to-big"): if the best-matching document fits in
    that many tokens, return ALL its chunks in document order, then the other documents'
    top-k hits. A mixed request ("event + 4 speakers + booths") ranks a brief's overview
    above most of its speaker bios, so plain top-k can silently drop people; a short
    brief is cheaper to include whole than to get wrong.
    """
    [vector] = embedder.embed([query])
    hits = _top_k(db, vector, k, event_id)
    if not hits or expand_budget_tokens is None:
        return hits
    whole = _whole_document(db, vector, hits[0].document_id, expand_budget_tokens)
    if whole is None:
        return hits
    return whole + [h for h in hits if h.document_id != hits[0].document_id]


def _whole_document(db: Session, vector: list[float], document_id: uuid.UUID, budget: int) -> list[Hit] | None:
    """All chunks of one document in order, or None if it doesn't fit the budget."""
    distance = Chunk.embedding.cosine_distance(vector)
    rows = db.execute(
        select(Chunk, Document.filename, distance.label("distance"))
        .join(Document, Document.id == Chunk.document_id)
        .where(Chunk.document_id == document_id)
        .order_by(Chunk.chunk_index)
        .limit(budget // 10 + 1)  # every chunk is >= ~10 tokens; bounds the fetch
    ).all()
    total = 0
    for chunk, _, _ in rows:
        total += count_tokens(chunk.content)
        if total > budget:
            return None
    return [Hit(c.id, c.document_id, filename, c.chunk_index, c.content, 1.0 - float(d), expanded=True)
            for c, filename, d in rows]


def _top_k(db: Session, vector: list[float], k: int, event_id: uuid.UUID | None) -> list[Hit]:
    distance = Chunk.embedding.cosine_distance(vector)
    stmt = (select(Chunk, Document.filename, distance.label("distance"))
            .join(Document, Document.id == Chunk.document_id)
            .order_by(distance)  # `<=>` in ORDER BY lets Postgres use the HNSW index
            .limit(k))
    if event_id is not None:
        # Note: HNSW finds nearest neighbours first, then this filter applies, so a
        # narrow filter can return fewer than k rows (see milestone-5a notes).
        stmt = stmt.where(Document.event_id == event_id)
    return [Hit(c.id, c.document_id, filename, c.chunk_index, c.content, 1.0 - float(d))
            for c, filename, d in db.execute(stmt).all()]
