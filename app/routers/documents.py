import uuid
from functools import lru_cache

from fastapi import APIRouter, Depends, File, Form, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.errors import ApiError, RuleViolation
from app.models import Chunk, Document
from app.routers.events import get_event_or_404
from rag.embeddings import Embedder, EmbeddingError, OpenAIEmbedder
from rag.extract import UnsupportedFile
from rag.ingest import EmptyDocument, ingest
from rag.retrieve import search

router = APIRouter(tags=["documents"])


@lru_cache
def _openai_embedder() -> OpenAIEmbedder:
    settings = get_settings()
    assert settings.openai_api_key is not None
    return OpenAIEmbedder(settings.openai_api_key.get_secret_value(), settings.embedding_model)


def get_embedder() -> Embedder:
    """Dependency (tests override it with a fake)."""
    if get_settings().openai_api_key is None:
        raise ApiError("embeddings_unavailable", "OPENAI_API_KEY is not set on the Event API", 503)
    return _openai_embedder()


class DocumentRead(BaseModel):
    id: uuid.UUID
    filename: str
    event_id: uuid.UUID | None
    chunks: int


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=2000)
    event_id: uuid.UUID | None = None
    k: int = Field(default=5, ge=1, le=20)
    # Small-to-big: if the best-matching document fits this many tokens, return all of it.
    expand_budget_tokens: int | None = Field(default=None, ge=100, le=20_000)


class SearchHit(BaseModel):
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    filename: str
    chunk_index: int
    content: str
    score: float
    expanded: bool


@router.post("/documents", response_model=DocumentRead, status_code=status.HTTP_201_CREATED)
def upload_document(
    file: UploadFile = File(...),
    event_id: uuid.UUID | None = Form(default=None),
    db: Session = Depends(get_db),
    embedder: Embedder = Depends(get_embedder),
) -> DocumentRead:
    """Upload a .txt, .md or .pdf: it is chunked, embedded and stored for search.

    A plain `def` on purpose: extraction, the OpenAI call and the DB writes all block,
    so FastAPI runs this in its threadpool instead of on the event loop."""
    if event_id is not None:
        get_event_or_404(db, event_id)
    limit = get_settings().max_upload_bytes
    data = file.file.read(limit + 1)  # sync: this endpoint runs in the threadpool
    if len(data) > limit:
        raise ApiError("file_too_large", f"file is larger than {limit} bytes", 413)
    try:
        document, n_chunks = ingest(db, file.filename or "upload", data, embedder, event_id)
    except UnsupportedFile as exc:
        raise RuleViolation("unsupported_file_type", str(exc))
    except EmptyDocument as exc:
        raise RuleViolation("empty_document", str(exc))
    except EmbeddingError as exc:
        db.rollback()
        raise ApiError("embedding_failed", str(exc), 502)
    return DocumentRead(id=document.id, filename=document.filename, event_id=document.event_id, chunks=n_chunks)


@router.get("/documents", response_model=list[DocumentRead])
def list_documents(db: Session = Depends(get_db)) -> list[DocumentRead]:
    rows = db.execute(
        select(Document, func.count(Chunk.id)).outerjoin(Chunk, Chunk.document_id == Document.id)
        .group_by(Document.id).order_by(Document.uploaded_at.desc())
    ).all()
    return [DocumentRead(id=d.id, filename=d.filename, event_id=d.event_id, chunks=n) for d, n in rows]


@router.post("/documents/search", response_model=list[SearchHit])
def search_documents(
    body: SearchRequest,
    db: Session = Depends(get_db),
    embedder: Embedder = Depends(get_embedder),
) -> list[SearchHit]:
    """Top-k chunks by cosine similarity, optionally only from one event's documents."""
    try:
        hits = search(db, body.query, embedder, body.k, body.event_id, body.expand_budget_tokens)
    except EmbeddingError as exc:
        raise ApiError("embedding_failed", str(exc), 502)
    return [SearchHit(**h.__dict__) for h in hits]
