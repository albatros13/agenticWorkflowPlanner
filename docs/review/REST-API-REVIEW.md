# REST API review

*Date: 2026-12-10 · Reviewed at commit `07b4d9a`. The fixes are described in [`REST-API-REVIEW-FIX.md`](REST-API-REVIEW-FIX.md).*

**Question:** can the main functions of the demo apps be performed programmatically, through the agents' REST API?

**Answer:** generating, validating and verifying, yes. Comparing models only for BPMN. Working with saved results,
hardly: that exists only in the demo apps.

## What the API offers

Every agent service has the same contract: `POST /agent/invoke_sync` takes `{"intent", "payload"}` and returns the
result. For example, to compare two saved BPMN models (`"explain": true` adds a summary by the LLM):

```json
{"intent": "compare_bpmn", "payload": {"run_ids": ["3ccd604e667f", "b707a4eb3a49"]}}
```

| Function of the demo | BPMN | Petri net | Petriflow | eFLINT generator | eFLINT verifier | Regulatory docs |
|---|---|---|---|---|---|---|
| Main task | ✅ | ✅ | ✅ | ✅ | ✅ | ⚠️ no service |
| Compare two models | ✅ | ❌ | ❌ | ❌ | – | – |
| Explain differences with AI | ✅ | ❌ | ❌ | – | – | – |
| Ask about or change a model by chat | ✅ | – | – | – | – | – |
| List and reopen saved results | ❌ | ❌ | ❌ | ❌ | ⚠️ needs a project id | ⚠️ no service |
| Upload and store your own | ❌ | ❌ | ❌ | – | – | ⚠️ no service |
| Delete | ❌ | ❌ | ❌ | ❌ | ❌ | ⚠️ no service |

– : the demo does not offer it either. `qualification_proposer` and `eflint_property_author` have no demo, so they
were not included.

## Gaps

| # | Gap | Consequence |
|---|---|---|
| **G1** | Petri nets and Petriflow models can be compared only in the demos. | Scripts cannot compare generated models. |
| **G2** | Saved results cannot be listed, read, stored or deleted. After a change by chat, only a version number is returned. Undo and copy are missing. | A script must keep everything itself, and cannot get at a changed model. |
| **G3** | `regulatory_docs` has no service. Its `upload_document` takes a path on the server. | The agent works only inside the coordinator. Put behind a service as it is, callers could read the server's files. |
| **G4** | `POST /agent/invoke` does the work before it answers (2.0 s for a handler that takes 2 s). | A long generation blocks, and polling `/agent/jobs/{id}` is pointless. |
| **G5** | There is no login, and `python -m agents.<agent>.service` listens on all network interfaces. | Anybody on the network can use the agents, and the LLM account behind them. |
| **G6** | The coordinator routes neither comparison nor chat about a BPMN model. | These are out of reach from the coordinator. |

Smaller observations:

- A failed `invoke_sync` returns HTTP 200 with `"status": "failed"`, and only a text says why.
- When Petriflow generation fails, the result does not set `artifacts_ref`; for Petri nets it does.

## Recommendation

Fix G1 and G2 first. Keep deleting out of the coordinator's chat, where nothing asks for confirmation.
Until then, scripts can use the demos' own `/api/*` endpoints.

## How it was checked

Functions that need no LLM were tried on copies of saved runs. The others were checked by reading the code.
