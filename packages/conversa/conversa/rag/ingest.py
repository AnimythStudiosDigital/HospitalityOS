"""
Ingestion: raw text in, embedded chunks in Postgres out.

Embedding is CPU-bound synchronous work (ONNX inference). Running it
directly inside an async request handler would block the event loop for
every other request, so it goes through the threadpool.

Domain-agnostic. Anything that knows what a room or a rate is lives in the
vertical - see the hospitality sync module, which calls ingest_text() to do
the actual chunking and embedding.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from fastapi.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession

from conversa.core import model_router
from conversa.rag.chunking import chunk_text
from conversa.rag import quality
from conversa.rag.models import (
    EMBEDDING_DIM,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeSourceType,
)


@dataclass
class IngestResult:
    document_id: int
    title: str
    chunks_created: int
    # Content the assistant will struggle to answer from. Advisory only -
    # the document is stored either way. See rag/quality.py.
    warnings: list[dict] = field(default_factory=list)


async def _embed(texts: list[str]) -> list[list[float]]:
    vectors = await run_in_threadpool(model_router.embed_documents, texts)
    # Belt and braces: the router already checks, but a mismatch here would
    # surface as an opaque database error rather than a fixable message.
    for v in vectors:
        if len(v) != EMBEDDING_DIM:
            raise ValueError(
                f"Embedding width {len(v)} does not match the "
                f"knowledge_chunks column ({EMBEDDING_DIM})."
            )
    return vectors


async def _build_chunks(hotel_id: int, raw_content: str) -> list[KnowledgeChunk]:
    """Chunk and embed, without touching the database.

    Separate so that an edit can do all the slow, fallible work - including
    an embedding failure - BEFORE it removes the chunks guests are being
    answered from today.
    """
    chunks = chunk_text(raw_content)
    if not chunks:
        raise ValueError("Document produced no chunks - is the content empty?")

    vectors = await _embed([c.text for c in chunks])
    return [
        KnowledgeChunk(
            hotel_id=hotel_id,
            chunk_text=chunk.text,
            embedding=vector,
            token_count=chunk.token_count,
        )
        for chunk, vector in zip(chunks, vectors)
    ]


def _result(document: KnowledgeDocument, n_chunks: int) -> IngestResult:
    return IngestResult(
        document_id=document.id,
        title=document.title,
        chunks_created=n_chunks,
        warnings=[
            {"code": w.code, "severity": w.severity, "message": w.message}
            for w in quality.assess(
                document.raw_content, label=f"{document.title!r}"
            )
        ],
    )


async def ingest_text(
    db: AsyncSession,
    *,
    hotel_id: int,
    title: str,
    raw_content: str,
    source_type: KnowledgeSourceType = KnowledgeSourceType.upload,
) -> IngestResult:
    """Chunk, embed and store one document. Caller commits."""
    new_chunks = await _build_chunks(hotel_id, raw_content)
    document = KnowledgeDocument(
        hotel_id=hotel_id,
        title=title,
        source_type=source_type,
        raw_content=raw_content,
    )
    document.chunks = new_chunks
    db.add(document)
    await db.flush()
    return _result(document, len(new_chunks))


async def replace_text(
    db: AsyncSession,
    document: KnowledgeDocument,
    *,
    title: str,
    raw_content: str,
    source_type: KnowledgeSourceType,
) -> IngestResult:
    """Rewrite a document in place: same id, fresh chunks. Caller commits.

    In place rather than delete-and-recreate so the id staff are editing
    stays valid, and so ai_requests rows citing the old chunks still point
    at a document that exists. The old chunks go - an edited answer must
    stop being retrievable the moment the edit is saved, or guests keep
    hearing the wording staff just corrected.

    If chunking or embedding fails, nothing has been changed: the new
    chunks are built before the old ones are touched.
    """
    new_chunks = await _build_chunks(document.hotel_id, raw_content)
    # The async session cannot lazy-load; the collection must be loaded
    # before it is replaced, or delete-orphan has nothing to orphan.
    await db.refresh(document, attribute_names=["chunks"])
    document.title = title
    document.raw_content = raw_content
    document.source_type = source_type
    document.chunks = new_chunks
    await db.flush()
    return _result(document, len(new_chunks))
