"""Vectorize a selected document into a Qdrant collection.

Pure orchestration: chunk the document (semantic, section-aware), embed the chunks with the
profile's embedder, ensure the target collection exists, and upsert one point per chunk with a
payload that keeps provenance (doc id, section, source location, text). Both the embedder and the
store are injected, so this module has no hard dependency on OpenAI or qdrant-client and is fully
unit-testable.
"""
from __future__ import annotations

import uuid

from pydantic import BaseModel

from agents.text_to_bpmn.pipeline.ingestion.base import Document
from agents.text_to_bpmn.pipeline.ingestion.chunker import SemanticChunker

from .config import VectorizationProfile
from .embeddings import Embedder
from .qdrant_store import VectorStore

# Stable namespace so a (doc_id, chunk_id) pair always maps to the same Qdrant point id —
# re-vectorizing a document overwrites its points instead of duplicating them.
_POINT_NS = uuid.UUID("6f9b2d21-1c2a-4f3e-9a7c-7d5b8e0a1f44")


class VectorizationResult(BaseModel):
    doc_id: str
    profile: str
    embedding_provider: str
    embedding_model: str
    dimension: int
    cluster: str
    collection: str
    chunks: int
    points_upserted: int            # 0 when the vectors were not uploaded
    uploaded: bool = True


def embed_document(
    document: Document,
    profile: VectorizationProfile,
    *,
    embedder: Embedder,
    title: str | None = None,
) -> list[dict]:
    """Chunk and embed ``document``: one point (id, vector, payload) per chunk. Stores nothing."""
    chunks = SemanticChunker(max_chars=profile.chunking.max_chars).chunk(document)
    if not chunks:
        raise ValueError("Document produced no chunks to vectorize.")

    vectors = embedder([c.text for c in chunks])
    if len(vectors) != len(chunks):
        raise RuntimeError(
            f"Embedder returned {len(vectors)} vectors for {len(chunks)} chunks."
        )
    return [
        {
            "id": str(uuid.uuid5(_POINT_NS, f"{document.id}:{chunk.id}")),
            "vector": vector,
            "payload": {
                "doc_id": document.id,
                "title": title or document.source_document,
                "chunk_id": chunk.id,
                "source_document": document.source_document,
                "section": chunk.section,
                "text": chunk.text,
                "page": chunk.location.page,
                "line_start": chunk.location.line_start,
                "line_end": chunk.location.line_end,
            },
        }
        for chunk, vector in zip(chunks, vectors, strict=True)
    ]


def upload_points(doc_id: str, points: list[dict], profile: VectorizationProfile, store: VectorStore) -> int:
    """Make ``points`` the vectors of ``doc_id`` in the profile's collection; returns how many."""
    store.ensure_collection(
        dimension=len(points[0]["vector"]),
        distance=profile.qdrant.distance,
        recreate=profile.qdrant.recreate_collection,
    )
    # Point ids are stable per (doc_id, chunk_id), but a changed chunking (max_chars, chunker
    # version) yields a different chunk set: drop the document's old chunks before writing.
    store.delete_document(doc_id)
    return store.upsert(points)


def describe_vectorization(
    doc_id: str, points: list[dict], profile: VectorizationProfile, *, profile_name: str, upserted: int | None
) -> VectorizationResult:
    """The result to report; ``upserted`` is None when the points were not uploaded."""
    return VectorizationResult(
        doc_id=doc_id,
        profile=profile_name,
        embedding_provider=profile.embedding.provider,
        embedding_model=profile.embedding.model,
        dimension=len(points[0]["vector"]),
        cluster=profile.qdrant.cluster,
        collection=profile.qdrant.collection,
        chunks=len(points),
        points_upserted=upserted or 0,
        uploaded=upserted is not None,
    )


def vectorize_document(
    document: Document,
    profile: VectorizationProfile,
    *,
    profile_name: str,
    embedder: Embedder,
    store: VectorStore,
    title: str | None = None,
) -> VectorizationResult:
    """Embed ``document`` and upload the vectors in one go."""
    points = embed_document(document, profile, embedder=embedder, title=title)
    upserted = upload_points(document.id, points, profile, store)
    return describe_vectorization(document.id, points, profile, profile_name=profile_name, upserted=upserted)
