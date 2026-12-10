"""Demo API: upload/find regulatory documents, then vectorize a selected one into Qdrant.

Thin HTTP shim over :class:`~agents.regulatory_docs.agent.RegulatoryDocsHandler`:

* ``POST /api/upload``      — register a document from pasted text (``{text, title}``)
* ``POST /api/upload_file`` — register a document from an uploaded file (markdown/txt/PDF/Word)
* ``GET  /api/documents``   — list/search uploaded documents (``?query=``)
* ``DELETE /api/documents/{doc_id}`` — remove a document and its vectors in Qdrant
* ``GET  /api/documents/{doc_id}/vectors`` — how many vectors Qdrant holds for a document
* ``GET  /api/profiles``    — vectorization options from ``config/vectorization.json``
* ``POST /api/vectorize``   — vectorize a selected document (``{doc_id, profile, upload}``; ``upload: false``
  saves the vectors in the library only)
* ``POST /api/upload_vectors`` — upload vectors saved in the library to Qdrant (``{doc_id, profile}``)
* ``GET  /api/vectorized``  — documents actually stored in Qdrant, per collection (``?profile=``)
* ``DELETE /api/vectorized`` — remove a document's vectors from a collection (``?profile=&doc_id=``)
* ``POST /api/search``      — semantic search over a profile's collection (``{query, profile, limit}``)

The static frontend at ``/`` lets you paste/upload, pick a document, choose a profile, and push
it to Qdrant. Mirrors the text->BPMN / text->eFLINT demos. New clients should talk to the
coordinator instead.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from demo_ui import mount_demo_ui

from agents.contract import AgentRequest
from agents.regulatory_docs.agent import (
    DELETE_DOCUMENT,
    DELETE_VECTORS,
    DOCUMENT_VECTORS,
    FIND_DOCUMENTS,
    LIST_VECTORIZED,
    SEARCH_VECTORS,
    UPLOAD_DOCUMENT,
    UPLOAD_VECTORS,
    VECTORIZE_DOCUMENT,
    RegulatoryDocsHandler,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="Regulatory docs — upload / find / vectorize")


def _handler() -> RegulatoryDocsHandler:
    """Build the agent handler (tests override this to inject offline embedder/store)."""
    return RegulatoryDocsHandler()


def _run(intent: str, payload: dict) -> dict:
    result = _handler().handle(AgentRequest(intent=intent, payload=payload))
    if not result.ok:
        raise HTTPException(status_code=422, detail=result.error)
    return result.output


class UploadRequest(BaseModel):
    text: str = Field(min_length=1)
    title: str = ""


class VectorizeRequest(BaseModel):
    doc_id: str = Field(min_length=1)
    profile: str = ""
    upload: bool = True


class UploadVectorsRequest(BaseModel):
    doc_id: str = Field(min_length=1)
    profile: str = ""


class SearchRequest(BaseModel):
    query: str = Field(min_length=1)
    profile: str = ""
    limit: int = Field(default=5, ge=1, le=50)


@app.post("/api/upload")
def upload(req: UploadRequest) -> dict:
    return _run(UPLOAD_DOCUMENT, {"text": req.text, "title": req.title or None})


# Uploads are read into memory; refuse anything larger (override with REGDOCS_MAX_UPLOAD_BYTES).
MAX_UPLOAD_BYTES = int(os.getenv("REGDOCS_MAX_UPLOAD_BYTES", str(25 * 1024 * 1024)))
_UPLOAD = File(...)


@app.post("/api/upload_file")
def upload_file(file: UploadFile = _UPLOAD) -> dict:
    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=f"File exceeds the {MAX_UPLOAD_BYTES}-byte upload limit.")
    suffix = Path(file.filename or "document.md").suffix or ".md"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name
    try:
        return _run(UPLOAD_DOCUMENT, {"path": tmp_path, "title": file.filename or None})
    finally:
        Path(tmp_path).unlink(missing_ok=True)


@app.get("/api/documents")
def documents(query: str = "") -> dict:
    return _run(FIND_DOCUMENTS, {"query": query or None})


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: str) -> dict:
    return _run(DELETE_DOCUMENT, {"doc_id": doc_id})


@app.get("/api/documents/{doc_id}/vectors")
def document_vectors(doc_id: str) -> dict:
    return _run(DOCUMENT_VECTORS, {"doc_id": doc_id})


@app.get("/api/profiles")
def profiles() -> dict:
    return {"profiles": _run(FIND_DOCUMENTS, {}).get("profiles", [])}


@app.post("/api/vectorize")
def vectorize(req: VectorizeRequest) -> dict:
    return _run(
        VECTORIZE_DOCUMENT, {"doc_id": req.doc_id, "profile": req.profile or None, "upload": req.upload}
    )


@app.post("/api/upload_vectors")
def upload_vectors(req: UploadVectorsRequest) -> dict:
    return _run(UPLOAD_VECTORS, {"doc_id": req.doc_id, "profile": req.profile or None})


@app.get("/api/vectorized")
def vectorized(profile: str = "") -> dict:
    return _run(LIST_VECTORIZED, {"profile": profile or None})


@app.delete("/api/vectorized")
def delete_vectors(profile: str, doc_id: str) -> dict:
    return _run(DELETE_VECTORS, {"profile": profile, "doc_id": doc_id})


@app.post("/api/search")
def search(req: SearchRequest) -> dict:
    return _run(
        SEARCH_VECTORS, {"query": req.query, "profile": req.profile or None, "limit": req.limit}
    )


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/")
def index() -> FileResponse:
    # no-cache: browsers revalidate (cheap 304) instead of showing a stale page after an update
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


mount_demo_ui(app)
app.mount("/", StaticFiles(directory=str(STATIC_DIR)), name="static")
