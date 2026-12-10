# regulatory_docs — document library + vectorization into Qdrant

The `regulatory_docs` agent lets a user **upload** regulatory documents, **find and select** one
from a library, and **vectorize** the selected document into **Qdrant** for later retrieval. The
`text_to_eflint` agent can also read library documents by `document_id`.

- **Intents:** `upload_document`, `find_documents`, `vectorize_document`, `list_vectorized`,
  `search_vectors`, `delete_document`, `document_vectors`, `upload_vectors` and `delete_vectors` (the last four: demo app only).
- **Registered:** in-process in `config/agents.json`. The coordinator routes the first five intents from
  chat, except that its uploads take pasted text only. Upload files through the demo app.

## Intents

| Intent | Payload | Output |
| --- | --- | --- |
| `upload_document` | `text` or `path`; optional `title`, `source_document` | `document` (the library record) and the available `profiles` |
| `find_documents` | optional `query` | `documents`, `count`, `profiles` |
| `vectorize_document` | `doc_id`; optional `profile` (default from config), `upload` (default true; false saves the vectors in the library only) | `vectorization` (collection, cluster, dimension, points, embedding model, `uploaded`) and the updated `document` |
| `upload_vectors` | `doc_id`; optional `profile` | uploads vectors saved in the library; same output as `vectorize_document`; demo only |
| `delete_document` | `doc_id` | the removed `document`, `vectors_deleted` and `unchecked` (unreadable collections); demo only, not advertised to the coordinator |
| `delete_vectors` | `doc_id`, `profile` (both required) | removes the document's vectors from that profile's collection: `vectors_deleted`; demo only, not advertised to the coordinator |
| `document_vectors` | `doc_id` | `vectors` (total) and the count per collection in `collections`; demo only |
| `list_vectorized` | optional `profile` (default: all profiles) | `collections` (cluster, collection, profiles, `documents`, and an `error` if that collection can't be read) and `count` |
| `search_vectors` | `query`; optional `profile`, `limit` (1–50, default 5) | `query`, `profile`, `cluster`, `collection` and `hits` (score, text, title, section and source location) |

## How it works

- **Document library** (`library.py`): a file-backed catalogue under the agent's private storage
  (`documents/<doc_id>/document.json` + `meta.json`). `doc_id` is a **content hash**, so
  re-uploading the same bytes is idempotent. It reuses the text→BPMN ingestion loaders, so
  Markdown, plain text, PDF and Word (`.docx`, without footnotes) are supported. Each record keeps its vectorization history.
- **Vectorization profiles** (`config.py`, `config/vectorization.json`): a named profile fixes
  the embedding backend (provider, model, dimension, batch size), the chunking, and the target
  Qdrant cluster, collection and distance. Swapping a model or collection is a config edit.
  Shipped profiles:
  - **`default`**: OpenAI `text-embedding-3-small`, 1536-d → cloud `main` cluster;
  - **`openai-large`**: `text-embedding-3-large`, 3072-d → cloud `main` cluster;
  - **`offline`**: a deterministic local hash embedder → in-process Qdrant (dev/tests only).
- **Embedders** (`embeddings.py`): `openai` (real embeddings, needs `OPENAI_API_KEY`) or `hash`
  (dependency-free and deterministic, but *not* semantically meaningful).
- **Qdrant store** (`qdrant_store.py`): clusters `main` / `kg` connect to **cloud Qdrant** using
  `QDRANT_URL` / `QDRANT_API_KEY` (or `QDRANT_URL_KG` / `QDRANT_API_KEY_KG`) from `.env`;
  `memory` uses qdrant-client's in-process mode.
- **Vectorizer** (`vectorizer.py`): section-aware chunking → embed → ensure the collection exists →
  upsert one point per chunk, with full **provenance** in the payload (doc id, chunk id, source,
  section, page, line range). Point IDs are a stable `uuid5(doc_id, chunk_id)`, so re-vectorizing
  **overwrites rather than duplicates**.
- The embedder and store are **injected** (`embedder_factory` / `store_factory` on
  `RegulatoryDocsHandler`), so the agent is fully testable offline.

## Demo app

```bash
uv sync --extra regulatory_docs        # or: cd agents/regulatory_docs && uv sync
uv run uvicorn agents.regulatory_docs.demo.main:app --port 8110   # open http://localhost:8110
```

Paste or upload a document (Markdown / txt / PDF / Word), search and select one, choose a vectorization
profile, and vectorize it. With **Upload to Qdrant store** ticked (the default) the vectors are
stored in the profile's collection; otherwise, or if the upload fails, they are kept in the library
and the document offers an upload button. The `offline` profile has no permanent store. The bin icon next to a document deletes it and its
vectors in Qdrant, after a confirmation that says how many vectors that is. If a collection known to
hold its vectors can't be reached, nothing is deleted.

| Endpoint | Purpose |
| --- | --- |
| `POST /api/upload` | Upload pasted text. |
| `POST /api/upload_file` | Upload a file (multipart). |
| `GET /api/documents?query=` | List or search the library. |
| `DELETE /api/documents/{doc_id}` | Delete a document and its vectors in Qdrant. |
| `GET /api/documents/{doc_id}/vectors` | Count the vectors Qdrant holds for a document. |
| `GET /api/profiles` | Vectorization profiles. |
| `POST /api/vectorize` | Vectorize `{doc_id, profile, upload}`. |
| `POST /api/upload_vectors` | Upload saved vectors `{doc_id, profile}` to Qdrant. |
| `GET /api/health` | Health check. |

The `default` and `openai-large` profiles need `OPENAI_API_KEY` and
`QDRANT_URL` / `QDRANT_API_KEY`; the `offline` profile needs nothing.

## Configuration

| Var | Default | Purpose |
| --- | --- | --- |
| `REGDOCS_DIR` | `agents/regulatory_docs/storage/documents` | Document library location. |
| `VECTORIZATION_CONFIG` | `config/vectorization.json` | Vectorization profiles. |
| `OPENAI_API_KEY` | — | OpenAI embeddings. |
| `QDRANT_URL` / `QDRANT_API_KEY` | — | Cloud `main` cluster. |
| `QDRANT_URL_KG` / `QDRANT_API_KEY_KG` | — | Optional cloud `kg` cluster. |

## Tests

`tests/regulatory_docs/` (52 tests) use the `hash` embedder and an in-memory vector store.
`test_cloud_qdrant.py` also writes to a throwaway collection on the **live cloud Qdrant** (and
deletes it) when `QDRANT_URL` / `QDRANT_API_KEY` are set; otherwise it skips.

## Next steps

- Use `search_vectors` to feed the semantic cache and verification agents.
- A contract service (`service.py`) like the other agents have, so this agent can also run over HTTP.
- End-to-end checks of large-document batching with OpenAI embeddings.
