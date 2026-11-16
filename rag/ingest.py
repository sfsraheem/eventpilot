"""Ingestion: extract -> chunk -> embed -> store. All-or-nothing: if embedding fails,
no Document row is left behind."""

import uuid

from sqlalchemy.orm import Session

from app.models import Chunk, Document
from rag.chunking import chunk_text
from rag.embeddings import Embedder
from rag.extract import extract_text


class EmptyDocument(ValueError):
    pass


def ingest(db: Session, filename: str, data: bytes, embedder: Embedder,
           event_id: uuid.UUID | None = None) -> tuple[Document, int]:
    text = extract_text(filename, data)
    chunks = chunk_text(text)
    if not chunks:
        raise EmptyDocument(f"'{filename}' has no extractable text")
    vectors = embedder.embed(chunks)  # before any DB write: a failure leaves nothing behind

    document = Document(filename=filename, event_id=event_id)
    db.add(document)
    db.flush()
    db.add_all(Chunk(document_id=document.id, chunk_index=i, content=c, embedding=v)
               for i, (c, v) in enumerate(zip(chunks, vectors, strict=True)))
    db.commit()
    return document, len(chunks)
