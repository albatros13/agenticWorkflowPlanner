"""Standalone HTTP service for the regulatory-docs agent.

    uvicorn agents.regulatory_docs.service:app --port 8111

Serves the shared agent contract (``/agent/manifest``, ``/agent/invoke_sync``, ``/agent/invoke``,
``/agent/jobs/{id}``) plus the typed endpoints below. Unlike the agent inside the coordinator, it
does not read files of its own machine: send the contents of a file instead of its path.
"""
from __future__ import annotations

import os

from pydantic import BaseModel, Field, model_validator

from agents.contract import AgentRequest
from agents.contract.service import make_agent_app, output_of, serve

from .agent import (DELETE_DOCUMENT, DOCUMENT_VECTORS, FIND_DOCUMENTS, LIST_VECTORIZED, SEARCH_VECTORS,
                    UPLOAD_DOCUMENT, VECTORIZE_DOCUMENT, RegulatoryDocsHandler)

_handler = RegulatoryDocsHandler(allow_paths=False)
app = make_agent_app("regulatory_docs agent", lambda: _handler)  # shared contract endpoints


class Upload(BaseModel):
    text: str | None = None
    content_base64: str | None = Field(default=None, description="or: a Markdown, text, PDF or Word file")
    filename: str | None = None
    title: str | None = None

    @model_validator(mode="after")
    def _one_source(self):
        if bool(self.text) == bool(self.content_base64):
            raise ValueError("provide exactly one of 'text' or 'content_base64'")
        return self


class Vectorize(BaseModel):
    profile: str | None = None
    upload: bool = Field(default=True, description="false: only save the vectors in the library")


class Search(BaseModel):
    query: str = Field(min_length=1)
    profile: str | None = None
    limit: int = Field(default=5, ge=1, le=50)


def _run(intent: str, body: BaseModel | None = None, **payload) -> dict:
    payload |= body.model_dump(exclude_none=True) if body else {}
    return output_of(_handler.handle(AgentRequest(intent=intent, payload=payload)))


@app.get("/documents")
def documents(query: str | None = None) -> dict:
    return _run(FIND_DOCUMENTS, query=query)


@app.post("/documents")
def upload(body: Upload) -> dict:
    return _run(UPLOAD_DOCUMENT, body)


@app.delete("/documents/{doc_id}")
def delete(doc_id: str) -> dict:
    """Delete the document, and its vectors in Qdrant."""
    return _run(DELETE_DOCUMENT, doc_id=doc_id)


@app.get("/documents/{doc_id}/vectors")
def vectors(doc_id: str) -> dict:
    return _run(DOCUMENT_VECTORS, doc_id=doc_id)


@app.post("/documents/{doc_id}/vectorize")
def vectorize(doc_id: str, body: Vectorize) -> dict:
    return _run(VECTORIZE_DOCUMENT, body, doc_id=doc_id)


@app.get("/vectorized")
def vectorized(profile: str | None = None) -> dict:
    return _run(LIST_VECTORIZED, profile=profile)


@app.post("/search")
def search(body: Search) -> dict:
    return _run(SEARCH_VECTORS, body)


def main() -> None:  # pragma: no cover - manual entrypoint
    serve(app, int(os.getenv("REGULATORY_DOCS_PORT", "8111")))


if __name__ == "__main__":  # pragma: no cover
    main()
