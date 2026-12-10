# REST API review — fixes

*Date: 2026-12-10 · Follows up [`REST-API-REVIEW.md`](REST-API-REVIEW.md). G1–G6 refer to that review.*

## Result

| Gap | Status |
|---|---|
| **G1** Compare Petri nets and Petriflow models | Fixed |
| **G2** Work with saved results | Fixed |
| **G3** Service for regulatory_docs | Fixed |
| **G4** Background jobs | Fixed |
| **G5** Access | Fixed for the agent services; the coordinator is limited to this machine by default |
| **G6** Coordinator | Comparison fixed; chat about a BPMN model remains |

| Function | BPMN | Petri net | Petriflow | eFLINT generator | eFLINT verifier | Regulatory docs |
|---|---|---|---|---|---|---|
| Main task | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| Compare two models, explain differences | ✅ | ✅ | ✅ | ❌ | – | – |
| Ask about or change a model by chat | ✅ | – | – | – | – | – |
| List and reopen saved results | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ (no full text) |
| Upload and store your own | ✅ | ✅ | ✅ | – | – | ✅ |
| Delete | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |

**Tests:** 998 passed, 17 skipped, 1 failed. The failure was there before: a byte order mark in a source file breaks
`test_no_module_outside_the_coordinator_imports_it`. The new tests are in `tests/test_rest_api.py`. They make no LLM
calls and cover all the gaps. The cloud Qdrant tests were not run.

## Behaviour that changed

Three things can affect existing scripts:

1. **`POST /agent/invoke` returns at once**, with a job that is usually `queued`. Poll `/agent/jobs/{id}`, or use
   `/agent/invoke_sync`, which works as before.
2. **`python -m agents.<agent>.service` listens on this machine only.** To let other machines in, set
   `AGENT_HOST=0.0.0.0` and `AGENT_API_TOKEN`.
3. **The coordinator's chat offers comparison**, because `config/agents.json` now lists three more intents.

## How to use it

### Saved models (G1, G2)

The services of `text_to_bpmn` (8120), `petri_net_generator` (8200) and `petriflow_generator` (8220) have the same endpoints:

| Endpoint | Body | Returns |
|---|---|---|
| `GET /models` | | `models`: each with `ref`, `name`, … |
| `POST /models` | `source` (the XML), `name` | `ref` |
| `GET /models/{ref}` | | the model in `source` |
| `DELETE /models/{ref}` | | |
| `POST /models/compare` | `refs` (two), or `a` and `b` (XML); `explain` | `comparison`, and `explanation` if asked for |

```bash
curl -s localhost:8200/models
curl -s localhost:8200/models/compare -H 'content-type: application/json' \
  -d '{"refs": ["3ccd604e667f", "b707a4eb3a49"], "explain": true}'
```

For BPMN there are also:

| Endpoint | Body | |
|---|---|---|
| `POST /models/{ref}/chat` | `message`, `version` | Ask or change. If the model changed, the answer contains the new one. |
| `POST /models/{ref}/version` | `version`, `base` | Undo, redo |
| `POST /models/{ref}/clone` | `version`, `name` | Copy |

If `version` (chat) or `base` is not the current version, the request is refused, so that nobody's change is lost.

Other agents:

- `text_to_eflint` (8091): `GET /models`, `GET` and `DELETE /models/{ref}`.
- `eflint_verifier` (8300): the same under `/verifications`, for verifications that belong to no project. Those of a
  project need its `project_id`, through `/agent/invoke_sync`.

Errors: 404 no such model, 409 changed in the meantime, 422 invalid, 503 no LLM. The same functions are intents for
`/agent/invoke_sync` (`list_petri_nets`, `compare_petriflow`, …), where a failed result has an `error_code`.

### Regulatory documents (G3)

`uv run uvicorn agents.regulatory_docs.service:app --port 8111`

| Endpoint | |
|---|---|
| `GET /documents?query=` | List or find |
| `POST /documents` | `text`, or `content_base64` and `filename`; `title` |
| `DELETE /documents/{id}` | Also deletes its vectors in Qdrant |
| `GET /documents/{id}/vectors`, `POST /documents/{id}/vectorize` | |
| `GET /vectorized`, `POST /search` | |

The service refuses paths. The agent inside the coordinator, and the demo, still accept them.

### Background jobs (G4)

Up to four jobs run at a time; with 100 unfinished, more are refused (503). Unfinished jobs are never dropped from the
table. Jobs are kept in memory, so they are lost on a restart.

### Access (G5)

| Variable | Effect |
|---|---|
| `AGENT_API_TOKEN` | The agent services require `Authorization: Bearer <token>`, except for `/health`. The coordinator sends it to remote agents. Set it in the environment rather than `.env`, which is read too late for the check at startup. |
| `AGENT_HOST` | Address to listen on, `127.0.0.1` by default. Any other needs a token. |

### Coordinator (G6)

- In the chat: *"Compare the Petriflow models"* (or BPMN models, Petri nets) compares the project's last two. Add
  *"explain"* for a summary by the LLM.
- `POST /coordinator/projects/{id}/compare` with `kind` (`bpmn`, `petri_net`, `petriflow`), `refs`, `explain`.

Only models of the project can be compared. Deleting is not reachable from the chat.

## Where

| Part | Files |
|---|---|
| Contract: jobs, token, `/models` endpoints, error codes | `agents/contract/service.py`, `operations.py` (new), `base.py`, `models.py` |
| Saved models | each agent's `agent.py` and `service.py`; `store.py` (new) in the Petri net and Petriflow agents, also used by their demos |
| Regulatory documents | `agents/regulatory_docs/service.py` (new), `agent.py` |
| Coordinator | `coordinator.py`, `intent.py`, `service.py`, `config/agents.json` |

## What remains

- **Chat about a BPMN model in the coordinator.** It may change the model, which in a project must go through the
  project's own steps and outdates its verification. Changing a project's model with *"Change the BPMN model: …"* works.
- **Comparing eFLINT specifications.** No demo has it, so there was nothing to expose.
- **The coordinator has no login.** If `AGENT_HOST` opens it to other machines, it only logs a warning. Its browser
  pages would need a sign-in.
- **Started with `uvicorn … --host 0.0.0.0`**, a service does not insist on a token; only `python -m` does.
- **Not changed:** a failed `invoke_sync` still returns HTTP 200, because the coordinator relies on it. A failed Petriflow
  generation still has no `artifacts_ref`.
