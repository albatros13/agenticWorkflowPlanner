"""The regulatory-docs agent handler.

Serves these intents behind the shared agent contract:

* ``upload_document``   — register a regulatory document (raw text or a file path) in the library;
* ``find_documents``    — list/search the library and surface vectorization options from config;
* ``vectorize_document``— chunk + embed a *selected* document and upsert it into a Qdrant cluster,
  using a vectorization profile from ``config/vectorization.json``; with ``upload: false`` the
  vectors are only saved in the library;
* ``upload_vectors``    — upload vectors saved in the library to Qdrant;
* ``list_vectorized``   — list the documents actually stored in the profiles' Qdrant collections
  (Qdrant is the source of truth, so this includes documents absent from the local library);
* ``search_vectors``    — semantic search: embed a query with a profile's model and return the
  nearest chunks from that profile's collection;
* ``delete_document``   — remove a document from the library and its vectors from Qdrant;
* ``document_vectors``  — count the vectors each Qdrant collection holds for a document.

Embedding/Qdrant wiring is injected (``embedder_factory`` / ``store_factory``) so the agent is
testable with a deterministic embedder and an in-memory store, and so provider/cluster choices
stay in config rather than in code.
"""
from __future__ import annotations

import base64
import os
import tempfile
from pathlib import Path
from typing import Callable

from agents.contract import AgentHandler, AgentManifest, AgentRequest, AgentResult, Capability
from agents.contract.models import JobStatus

from .config import EmbeddingConfig, QdrantConfig, VectorizationConfig, VectorizationProfile
from .embeddings import Embedder, build_embedder
from .library import DocumentLibrary, DocumentRecord, default_library_root
from .qdrant_store import VectorStore, build_store
from .vectorizer import VectorizationResult, describe_vectorization, embed_document, upload_points

AGENT_NAME = "regulatory_docs"
UPLOAD_DOCUMENT = "upload_document"
FIND_DOCUMENTS = "find_documents"
VECTORIZE_DOCUMENT = "vectorize_document"
LIST_VECTORIZED = "list_vectorized"
SEARCH_VECTORS = "search_vectors"
DELETE_DOCUMENT = "delete_document"
DOCUMENT_VECTORS = "document_vectors"
UPLOAD_VECTORS = "upload_vectors"
DELETE_VECTORS = "delete_vectors"
INTENTS = (UPLOAD_DOCUMENT, FIND_DOCUMENTS, VECTORIZE_DOCUMENT, LIST_VECTORIZED, SEARCH_VECTORS, DELETE_DOCUMENT,
           DOCUMENT_VECTORS, UPLOAD_VECTORS, DELETE_VECTORS)

MAX_UPLOAD_BYTES = int(os.getenv("REGDOCS_MAX_UPLOAD_BYTES", str(25 * 1024 * 1024)))

EmbedderFactory = Callable[[EmbeddingConfig], Embedder]
StoreFactory = Callable[[QdrantConfig], VectorStore]


def _target_name(target: dict) -> str:
    return f"{target['cluster']}/{target['collection']}"


class RegulatoryDocsHandler(AgentHandler):
    def __init__(
        self,
        *,
        library: DocumentLibrary | None = None,
        config: VectorizationConfig | None = None,
        embedder_factory: EmbedderFactory | None = None,
        store_factory: StoreFactory | None = None,
        allow_paths: bool = True,
    ):
        """``allow_paths=False``: refuse to read files of this machine, for callers elsewhere."""
        self._allow_paths = allow_paths
        self._library = library
        self._config = config
        self._embedder_factory = embedder_factory or build_embedder
        self._store_factory = store_factory or build_store
        # Clients are reused across requests (a cloud Qdrant / OpenAI client per call meant a new
        # TLS connection per request), keyed by the profile section that configures them.
        self._embedders: dict[str, Embedder] = {}
        self._stores: dict[str, VectorStore] = {}

    # ---- contract ------------------------------------------------------------
    def manifest(self) -> AgentManifest:
        # DELETE_DOCUMENT and DELETE_VECTORS are deliberately not advertised: the coordinator's LLM router offers every
        # manifest capability to chat, where nothing asks for confirmation before deleting.
        return AgentManifest(
            name=AGENT_NAME,
            version="0.1.0",
            description="Upload/find regulatory documents and vectorize a selected one into Qdrant.",
            supports_async=False,
            capabilities=[
                Capability(
                    intent=UPLOAD_DOCUMENT,
                    description="Register a regulatory document: raw text, the contents of a file, or a file path.",
                    input_schema={
                        "type": "object",
                        "properties": {
                            "text": {"type": "string"},
                            "path": {"type": "string", "description": "not for a remote service"},
                            "content_base64": {"type": "string"},
                            "filename": {"type": "string", "description": "of content_base64"},
                            "title": {"type": "string"},
                            "source_document": {"type": "string"},
                        },
                        "anyOf": [{"required": ["text"]}, {"required": ["path"]},
                                  {"required": ["content_base64", "filename"]}],
                    },
                ),
                Capability(
                    intent=FIND_DOCUMENTS,
                    description="List or search uploaded documents; returns vectorization options.",
                    input_schema={
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                    },
                ),
                Capability(
                    intent=VECTORIZE_DOCUMENT,
                    description="Vectorize a selected document into Qdrant using a config profile.",
                    input_schema={
                        "type": "object",
                        "properties": {
                            "doc_id": {"type": "string"},
                            "profile": {"type": "string"},
                            "upload": {"type": "boolean", "default": True},
                        },
                        "required": ["doc_id"],
                    },
                ),
                Capability(
                    intent=LIST_VECTORIZED,
                    description="List documents stored in Qdrant, per profile collection.",
                    input_schema={
                        "type": "object",
                        "properties": {"profile": {"type": "string"}},
                    },
                ),
                Capability(
                    intent=SEARCH_VECTORS,
                    description="Semantic search over a profile's Qdrant collection.",
                    input_schema={
                        "type": "object",
                        "properties": {
                            "query": {"type": "string"},
                            "profile": {"type": "string"},
                            "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                        },
                        "required": ["query"],
                    },
                ),
            ],
        )

    def handle(self, request: AgentRequest) -> AgentResult:
        try:
            if request.intent == UPLOAD_DOCUMENT:
                return self._upload(request)
            if request.intent == FIND_DOCUMENTS:
                return self._find(request)
            if request.intent == VECTORIZE_DOCUMENT:
                return self._vectorize(request)
            if request.intent == LIST_VECTORIZED:
                return self._list_vectorized(request)
            if request.intent == SEARCH_VECTORS:
                return self._search(request)
            if request.intent == DELETE_DOCUMENT:
                return self._delete(request)
            if request.intent == DOCUMENT_VECTORS:
                return self._document_vectors(request)
            if request.intent == UPLOAD_VECTORS:
                return self._upload_vectors(request)
            if request.intent == DELETE_VECTORS:
                return self._delete_vectors(request)
        except KeyError as exc:  # no such document or profile
            return self._fail(request.intent, f"{type(exc).__name__}: {exc}", "not_found")
        except Exception as exc:  # surface library/embedding/Qdrant failures uniformly
            return self._fail(request.intent, f"{type(exc).__name__}: {exc}")
        return self._fail(
            request.intent,
            f"Unsupported intent {request.intent!r}; this agent serves "
            + ", ".join(repr(i) for i in INTENTS) + ".",
        )

    # ---- intents -------------------------------------------------------------
    def _upload(self, request: AgentRequest) -> AgentResult:
        payload = request.payload
        text = payload.get("text")
        path = payload.get("path")
        if path and not self._allow_paths:
            return self._fail(request.intent, "This service does not read files by path: "
                              "send 'content_base64' and 'filename' instead.")
        if payload.get("content_base64"):
            record = self._add_file(payload["content_base64"], payload.get("filename"), payload.get("title"))
        elif path:
            record = self._lib().add_from_path(path, name=payload.get("title"))
        elif text and text.strip():
            record = self._lib().add_from_text(
                text,
                title=payload.get("title"),
                source_document=payload.get("source_document"),
            )
        else:
            return self._fail(request.intent, "payload must provide non-empty 'text' or a 'path'.")
        return AgentResult(
            agent=AGENT_NAME,
            intent=request.intent,
            status=JobStatus.succeeded,
            output={"document": record.model_dump(), "profiles": self._cfg().summaries()},
            artifacts_ref=record.doc_id,
        )

    def _add_file(self, content: str, filename: str | None, title: str | None) -> DocumentRecord:
        name = Path(filename).name if isinstance(filename, str) else ""
        if not isinstance(content, str) or not name:
            raise ValueError("'content_base64' needs a 'filename'.")
        if len(content) * 3 // 4 > MAX_UPLOAD_BYTES + 2:
            raise ValueError(f"The file exceeds the {MAX_UPLOAD_BYTES}-byte upload limit.")
        data = base64.b64decode(content, validate=True)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / f"document{Path(name).suffix or '.md'}"
            path.write_bytes(data)
            return self._lib().add_from_path(path, name=title or name)

    def _find(self, request: AgentRequest) -> AgentResult:
        records = self._lib().find(request.payload.get("query"))
        return AgentResult(
            agent=AGENT_NAME,
            intent=request.intent,
            status=JobStatus.succeeded,
            output={
                "documents": [r.model_dump() for r in records],
                "count": len(records),
                "profiles": self._cfg().summaries(),
            },
        )

    def _vectorize(self, request: AgentRequest) -> AgentResult:
        doc_id = (request.payload.get("doc_id") or "").strip()
        if not doc_id:
            return self._fail(request.intent, "payload.doc_id is required.")
        library = self._lib()
        document = library.load_document(doc_id)  # KeyError -> handled as failure

        profile_name = request.payload.get("profile") or self._cfg().default_profile
        profile = self._cfg().profile(profile_name)

        points = embed_document(
            document, profile, embedder=self._embedder(profile.embedding), title=library.get(doc_id).title
        )
        # Saved first in either case, so a failed upload can be retried without embedding again.
        record = library.save_vectors(
            doc_id,
            profile_name,
            {
                "provider": profile.embedding.provider,
                "embedding_model": profile.embedding.model,
                "cluster": profile.qdrant.cluster,
                "collection": profile.qdrant.collection,
            },
            points,
        )
        if request.payload.get("upload", True):
            return self._push(request.intent, doc_id, profile_name, profile, points)
        result = describe_vectorization(doc_id, points, profile, profile_name=profile_name, upserted=None)
        return self._vectorized(request.intent, result, record)

    def _upload_vectors(self, request: AgentRequest) -> AgentResult:
        doc_id = (request.payload.get("doc_id") or "").strip()
        profile_name = request.payload.get("profile") or self._cfg().default_profile
        profile = self._cfg().profile(profile_name)
        info, points = self._lib().load_vectors(doc_id, profile_name)  # KeyError -> failure
        embedding = profile.embedding
        if (info.get("provider"), info.get("embedding_model")) != (embedding.provider, embedding.model):
            return self._fail(request.intent, f"The saved vectors were made with {info.get('embedding_model')}, but "
                              f"profile {profile_name!r} now uses {embedding.model}. Vectorize the document again.")
        return self._push(request.intent, doc_id, profile_name, profile, points)

    def _push(
        self, intent: str, doc_id: str, profile_name: str, profile: VectorizationProfile, points: list[dict]
    ) -> AgentResult:
        """Upload saved vectors to Qdrant; the local copy goes once they are stored there."""
        library = self._lib()
        try:
            upserted = upload_points(doc_id, points, profile, self._store(profile.qdrant))
        except Exception as exc:  # noqa: BLE001 - say what did succeed
            return self._fail(intent, f"The vectors were saved in the library but not uploaded to Qdrant "
                              f"({type(exc).__name__}: {exc}).")
        result = describe_vectorization(doc_id, points, profile, profile_name=profile_name, upserted=upserted)
        library.record_vectorization(
            doc_id,
            {
                "profile": profile_name,
                "collection": result.collection,
                "cluster": result.cluster,
                "dimension": result.dimension,
                "points": result.points_upserted,
                "embedding_model": result.embedding_model,
            },
        )
        return self._vectorized(intent, result, library.discard_vectors(doc_id, profile_name))

    @staticmethod
    def _vectorized(intent: str, result: VectorizationResult, record: DocumentRecord) -> AgentResult:
        return AgentResult(
            agent=AGENT_NAME,
            intent=intent,
            status=JobStatus.succeeded,
            output={"vectorization": result.model_dump(), "document": record.model_dump()},
            artifacts_ref=result.doc_id,
        )

    def _list_vectorized(self, request: AgentRequest) -> AgentResult:
        """Documents per (cluster, collection) of the selected profile(s), read from Qdrant.

        Each target is queried independently so one unreachable cluster reports an error for its
        own collection instead of failing the whole listing.
        """
        cfg = self._cfg()
        requested = request.payload.get("profile")
        names = [requested] if requested else cfg.profile_names()
        library_ids = self._lib().ids()

        targets: dict[tuple[str, str], dict] = {}
        for name in names:
            profile = cfg.profile(name)
            key = (profile.qdrant.cluster, profile.qdrant.collection)
            if key in targets:
                targets[key]["profiles"].append(name)
                continue
            target = {
                "cluster": key[0],
                "collection": key[1],
                "profiles": [name],
                "documents": [],
                "error": None,
            }
            try:
                docs = self._store(profile.qdrant).list_documents()
                target["documents"] = [
                    {**d, "in_library": d["doc_id"] in library_ids} for d in docs
                ]
            except Exception as exc:  # noqa: BLE001 - surface per-collection failures
                target["error"] = f"{type(exc).__name__}: {exc}"
            targets[key] = target

        collections = list(targets.values())
        return AgentResult(
            agent=AGENT_NAME,
            intent=request.intent,
            status=JobStatus.succeeded,
            output={
                "collections": collections,
                "count": sum(len(c["documents"]) for c in collections),
            },
        )

    def _search(self, request: AgentRequest) -> AgentResult:
        query = (request.payload.get("query") or "").strip()
        if not query:
            return self._fail(request.intent, "payload.query is required.")
        profile_name = request.payload.get("profile") or self._cfg().default_profile
        profile = self._cfg().profile(profile_name)
        limit = max(1, min(int(request.payload.get("limit") or 5), 50))

        vector = self._embedder(profile.embedding)([query])[0]
        hits = self._store(profile.qdrant).search(vector, limit)
        library_ids = self._lib().ids()
        for hit in hits:
            hit["in_library"] = hit.get("doc_id") in library_ids
        return AgentResult(
            agent=AGENT_NAME,
            intent=request.intent,
            status=JobStatus.succeeded,
            output={
                "query": query,
                "profile": profile_name,
                "cluster": profile.qdrant.cluster,
                "collection": profile.qdrant.collection,
                "hits": hits,
            },
        )

    def _delete(self, request: AgentRequest) -> AgentResult:
        doc_id = (request.payload.get("doc_id") or "").strip()
        if not doc_id:
            return self._fail(request.intent, "payload.doc_id is required.")
        library = self._lib()
        library.get(doc_id)  # KeyError -> handled as failure
        targets = self._vector_targets(doc_id)

        # A collection known to hold this document must be reachable; otherwise its vectors would be
        # orphaned. Check them all before deleting anything. The document itself goes last, so a
        # failure part-way leaves it in the library and the delete can be repeated.
        unchecked = [t for t in targets if t["error"]]
        known = [t for t in unchecked if t["recorded"]]
        if known:
            return self._fail(request.intent, "Nothing was deleted, because the document's vectors could "
                              "not be reached: " + "; ".join(f"{_target_name(t)} ({t['error']})" for t in known))
        for target in targets:
            if target["vectors"]:
                self._store(target["qdrant"]).delete_document(doc_id)
        record = library.delete(doc_id)
        return AgentResult(
            agent=AGENT_NAME,
            intent=request.intent,
            status=JobStatus.succeeded,
            output={
                "document": record.model_dump(),
                "vectors_deleted": sum(t["vectors"] for t in targets),
                "unchecked": [_target_name(t) for t in unchecked],
            },
        )

    def _delete_vectors(self, request: AgentRequest) -> AgentResult:
        """Remove one document's vectors from the profile's collection, and from nowhere else.

        The document need not be in the library: the collection may hold others.
        """
        doc_id = (request.payload.get("doc_id") or "").strip()
        profile = request.payload.get("profile")
        if not doc_id or not profile:  # no default profile: deleting must name its target
            return self._fail(request.intent, "payload.doc_id and payload.profile are required.")
        qdrant = self._cfg().profile(profile).qdrant
        store = self._store(qdrant)
        vectors = sum(d["chunks"] for d in store.list_documents() if d["doc_id"] == doc_id)
        if not vectors:
            return self._fail(request.intent,
                              f"{qdrant.cluster}/{qdrant.collection} holds no vectors of document {doc_id!r}.")
        store.delete_document(doc_id)
        if doc_id in self._lib().ids():
            self._lib().forget_vectorization(doc_id, qdrant.cluster, qdrant.collection)
        return AgentResult(
            agent=AGENT_NAME,
            intent=request.intent,
            status=JobStatus.succeeded,
            output={"doc_id": doc_id, "cluster": qdrant.cluster, "collection": qdrant.collection,
                    "vectors_deleted": vectors},
        )

    def _document_vectors(self, request: AgentRequest) -> AgentResult:
        doc_id = (request.payload.get("doc_id") or "").strip()
        targets = self._vector_targets(doc_id)  # KeyError -> handled as failure
        return AgentResult(
            agent=AGENT_NAME,
            intent=request.intent,
            status=JobStatus.succeeded,
            output={
                "doc_id": doc_id,
                "vectors": sum(t["vectors"] for t in targets),
                "collections": [{k: v for k, v in t.items() if k != "qdrant"} for t in targets],
            },
        )

    # ---- helpers -------------------------------------------------------------
    def _vector_targets(self, doc_id: str) -> list[dict]:
        """How many vectors of ``doc_id`` each collection holds, as counted in Qdrant.

        Covers every profile's collection plus those the document was recorded in (``recorded``),
        which may no longer have a profile. An unreadable collection reports an ``error``.
        """
        recorded = {
            (v.get("cluster") or "main", v["collection"])
            for v in self._lib().get(doc_id).vectorizations if v.get("collection")
        }
        configs: dict[tuple[str, str], QdrantConfig] = {}
        for name in self._cfg().profile_names():
            qdrant = self._cfg().profile(name).qdrant
            configs.setdefault((qdrant.cluster, qdrant.collection), qdrant)
        for cluster, collection in sorted(recorded):
            configs.setdefault((cluster, collection), QdrantConfig(cluster=cluster, collection=collection))

        targets = []
        for key, qdrant in configs.items():
            target = {"cluster": key[0], "collection": key[1], "recorded": key in recorded,
                      "vectors": 0, "error": None, "qdrant": qdrant}
            try:
                target["vectors"] = sum(
                    d["chunks"] for d in self._store(qdrant).list_documents() if d["doc_id"] == doc_id
                )
            except Exception as exc:  # noqa: BLE001 - surface per-collection failures
                target["error"] = f"{type(exc).__name__}: {exc}"
            targets.append(target)
        return targets

    def _lib(self) -> DocumentLibrary:
        if self._library is None:
            self._library = DocumentLibrary(default_library_root())
        return self._library

    def _embedder(self, cfg: EmbeddingConfig) -> Embedder:
        key = cfg.model_dump_json()
        if key not in self._embedders:
            self._embedders[key] = self._embedder_factory(cfg)
        return self._embedders[key]

    def _store(self, cfg: QdrantConfig) -> VectorStore:
        key = cfg.model_dump_json()
        if key not in self._stores:
            self._stores[key] = self._store_factory(cfg)
        return self._stores[key]

    def _cfg(self) -> VectorizationConfig:
        if self._config is None:
            self._config = VectorizationConfig.load()
        return self._config

    @staticmethod
    def _fail(intent: str, error: str, code: str | None = None) -> AgentResult:
        return AgentResult(
            agent=AGENT_NAME, intent=intent, status=JobStatus.failed, error=error, error_code=code
        )
