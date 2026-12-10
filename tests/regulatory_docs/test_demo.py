"""Demo API — offline via an injected hash embedder + in-memory store (no keys/network)."""
import agents.regulatory_docs.demo.main as demo
from fastapi.testclient import TestClient

from agents.regulatory_docs.agent import RegulatoryDocsHandler
from agents.regulatory_docs.config import VectorizationConfig
from agents.regulatory_docs.library import DocumentLibrary

from .conftest import InMemoryStore, offline_embedder_factory, store_factory_for

MD = "# Export Control\n\n## Clause 1\nDual-use goods require a licence.\n"

CFG = {
    "default_profile": "offline",
    "profiles": {"offline": {"embedding": {"provider": "hash", "dimension": 16},
                             "qdrant": {"cluster": "memory", "collection": "regs"}}},
}


def _client(tmp_path, store):
    handler = RegulatoryDocsHandler(
        library=DocumentLibrary(tmp_path),
        config=VectorizationConfig.model_validate(CFG),
        embedder_factory=offline_embedder_factory,
        store_factory=store_factory_for(store),
    )
    demo._handler = lambda: handler  # type: ignore[attr-defined]
    return TestClient(demo.app)


def test_upload_find_vectorize_over_http(tmp_path):
    store = InMemoryStore()
    client = _client(tmp_path, store)

    up = client.post("/api/upload", json={"text": MD, "title": "Export Control"})
    assert up.status_code == 200, up.text
    doc_id = up.json()["document"]["doc_id"]

    docs = client.get("/api/documents", params={"query": "export"})
    assert docs.status_code == 200 and docs.json()["count"] == 1

    profiles = client.get("/api/profiles")
    assert any(p["name"] == "offline" for p in profiles.json()["profiles"])

    vec = client.post("/api/vectorize", json={"doc_id": doc_id, "profile": "offline"})
    assert vec.status_code == 200, vec.text
    assert vec.json()["vectorization"]["points_upserted"] == store.count() > 0


def test_vectorize_unknown_doc_is_422(tmp_path):
    client = _client(tmp_path, InMemoryStore())
    resp = client.post("/api/vectorize", json={"doc_id": "missing"})
    assert resp.status_code == 422


def test_empty_upload_rejected(tmp_path):
    client = _client(tmp_path, InMemoryStore())
    assert client.post("/api/upload", json={"text": ""}).status_code == 422


def test_health_ok(tmp_path):
    _client(tmp_path, InMemoryStore())
    assert TestClient(demo.app).get("/api/health").json() == {"status": "ok"}


def test_uploaded_file_is_listed_and_can_be_deleted(tmp_path):
    store = InMemoryStore()
    client = _client(tmp_path, store)
    up = client.post("/api/upload_file", files={"file": ("act.md", MD.encode(), "text/markdown")})
    assert up.status_code == 200, up.text
    doc_id = up.json()["document"]["doc_id"]
    assert [d["title"] for d in client.get("/api/documents").json()["documents"]] == ["act.md"]
    other = client.post("/api/upload", json={"text": "# Tax\nFile annually."}).json()["document"]["doc_id"]
    assert client.get(f"/api/documents/{doc_id}/vectors").json()["vectors"] == 0
    for d in (doc_id, other):
        client.post("/api/vectorize", json={"doc_id": d, "profile": "offline"})
    kept = client.get(f"/api/documents/{other}/vectors").json()["vectors"]
    info = client.get(f"/api/documents/{doc_id}/vectors").json()
    assert info["vectors"] > 0 and info["vectors"] + kept == store.count()
    assert [(c["collection"], c["vectors"]) for c in info["collections"]] == [("regs", info["vectors"])]

    gone = client.delete(f"/api/documents/{doc_id}")
    assert gone.status_code == 200 and gone.json()["vectors_deleted"] == info["vectors"]
    assert [d["doc_id"] for d in client.get("/api/documents").json()["documents"]] == [other]
    assert store.count() == kept > 0  # only the deleted document's vectors are removed
    assert client.get(f"/api/documents/{doc_id}/vectors").status_code == 422
    assert client.delete(f"/api/documents/{doc_id}").status_code == 422


def test_delete_only_the_vectors_of_a_document(tmp_path):
    store = InMemoryStore()
    client = _client(tmp_path, store)
    ids = [client.post("/api/upload", json={"text": t}).json()["document"]["doc_id"] for t in (MD, "# Tax\nFile annually.")]
    for d in ids:
        client.post("/api/vectorize", json={"doc_id": d, "profile": "offline"})
    total, mine = store.count(), client.get(f"/api/documents/{ids[0]}/vectors").json()["vectors"]
    gone = client.delete("/api/vectorized", params={"profile": "offline", "doc_id": ids[0]})
    assert gone.status_code == 200 and gone.json()["vectors_deleted"] == mine > 0
    assert store.count() == total - mine > 0
    docs = {d["doc_id"]: d for d in client.get("/api/documents").json()["documents"]}
    assert set(docs) == set(ids)  # the documents stay in the library
    assert not docs[ids[0]]["vectorized"] and docs[ids[1]]["vectorized"]
    for params in ({"profile": "offline", "doc_id": ids[0]}, {"doc_id": ids[1]}, {"profile": "", "doc_id": ids[1]},
                   {"profile": "nope", "doc_id": ids[1]}):
        assert client.delete("/api/vectorized", params=params).status_code == 422
    assert store.count() == total - mine


def test_delete_when_qdrant_is_unreachable(tmp_path):
    class Down(InMemoryStore):
        def list_documents(self):
            raise ConnectionError("cluster down")

    _client(tmp_path, InMemoryStore())
    plain = TestClient(demo.app).post("/api/upload", json={"text": "# Tax\nFile annually."}).json()["document"]["doc_id"]
    doc_id = TestClient(demo.app).post("/api/upload", json={"text": MD}).json()["document"]["doc_id"]
    TestClient(demo.app).post("/api/vectorize", json={"doc_id": doc_id})

    client = _client(tmp_path, Down())
    # Vectors are known to exist: keep the document, so the delete can be repeated later.
    resp = client.delete(f"/api/documents/{doc_id}")
    assert resp.status_code == 422 and "cluster down" in resp.json()["detail"]
    # Never vectorized: an unreachable cluster does not stand in the way, but is reported.
    resp = client.delete(f"/api/documents/{plain}")
    assert resp.status_code == 200 and resp.json()["unchecked"] == ["memory/regs"]
    assert [d["doc_id"] for d in client.get("/api/documents").json()["documents"]] == [doc_id]


def test_delete_covers_a_collection_that_no_longer_has_a_profile(tmp_path):
    store = InMemoryStore()
    client = _client(tmp_path, store)
    doc_id = client.post("/api/upload", json={"text": MD}).json()["document"]["doc_id"]
    client.post("/api/vectorize", json={"doc_id": doc_id})
    renamed = {"default_profile": "p", "profiles": {"p": {"embedding": {"provider": "hash"},
                                                         "qdrant": {"cluster": "memory", "collection": "new"}}}}
    stores = {"regs": store, "new": InMemoryStore()}
    handler = RegulatoryDocsHandler(library=DocumentLibrary(tmp_path), config=VectorizationConfig.model_validate(renamed),
                                    store_factory=lambda cfg: stores[cfg.collection])
    demo._handler = lambda: handler  # type: ignore[attr-defined]
    assert client.delete(f"/api/documents/{doc_id}").json()["vectors_deleted"] > 0
    assert store.count() == 0


def test_delete_is_not_advertised_to_the_coordinator():
    assert "delete_document" not in {c.intent for c in RegulatoryDocsHandler().manifest().capabilities}


def _post(client, path, doc_id, **extra):
    return client.post(path, json={"doc_id": doc_id, "profile": "offline", **extra})


def _only_document(client):
    (doc,) = client.get("/api/documents").json()["documents"]
    return doc


def test_vectorize_without_upload_then_upload(tmp_path):
    store = InMemoryStore()
    client = _client(tmp_path, store)
    doc_id = client.post("/api/upload", json={"text": MD}).json()["document"]["doc_id"]

    out = _post(client, "/api/vectorize", doc_id, upload=False).json()
    n = out["vectorization"]["chunks"]
    assert out["vectorization"]["uploaded"] is False and n > 0
    assert store.count() == 0
    doc = _only_document(client)
    assert doc["vectorized"] is False
    assert [(v["profile"], v["vectors"]) for v in doc["local_vectors"]] == [("offline", n)]

    up = _post(client, "/api/upload_vectors", doc_id)
    assert up.status_code == 200 and up.json()["vectorization"]["points_upserted"] == store.count() == n
    doc = _only_document(client)
    assert doc["vectorized"] is True and doc["local_vectors"] == []
    assert not list((tmp_path / doc_id / "vectors").iterdir())
    assert _post(client, "/api/upload_vectors", doc_id).status_code == 422  # nothing left to upload


def test_failed_upload_keeps_the_vectors_for_a_retry(tmp_path):
    class Down(InMemoryStore):
        def upsert(self, points):
            raise ConnectionError("cluster down")

    client = _client(tmp_path, Down())
    doc_id = client.post("/api/upload", json={"text": MD}).json()["document"]["doc_id"]
    resp = _post(client, "/api/vectorize", doc_id)
    assert resp.status_code == 422 and "saved in the library" in resp.json()["detail"]
    assert _only_document(client)["local_vectors"] and not _only_document(client)["vectorized"]

    store = InMemoryStore()
    client = _client(tmp_path, store)
    assert _post(client, "/api/upload_vectors", doc_id).status_code == 200
    assert store.count() > 0


def test_saved_vectors_of_another_model_are_not_uploaded(tmp_path):
    store = InMemoryStore()
    client = _client(tmp_path, store)
    doc_id = client.post("/api/upload", json={"text": MD}).json()["document"]["doc_id"]
    _post(client, "/api/vectorize", doc_id, upload=False)
    changed = VectorizationConfig.model_validate(CFG)
    changed.profiles["offline"].embedding.model = "newer-hash"
    handler = RegulatoryDocsHandler(library=DocumentLibrary(tmp_path), config=changed,
                                    store_factory=store_factory_for(store))
    demo._handler = lambda: handler  # type: ignore[attr-defined]
    resp = _post(client, "/api/upload_vectors", doc_id)
    assert resp.status_code == 422 and "Vectorize the document again" in resp.json()["detail"]
    assert store.count() == 0
