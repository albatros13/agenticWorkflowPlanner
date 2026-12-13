# Agentic Workflow Planner — Overview

*What each agent does, how they exchange data, and what is left to build. As of 2026-11-12.*

Sources: agent READMEs, `docs/planning-instructions/*`, `docs/review/*`, `docs/research/*`.

---

## 1. The system in one slide

- **A verified process compiler with an LLM front end.** Natural language goes in. Formal models
  come out: BPMN, DMN, Petri nets and eFLINT, and each one is checked before it is accepted.
- **The LLM classifies and drafts. Code compiles, validates and routes.** There is no direct path
  from an LLM to XML, and the LLM's prose never decides which agent runs.
- **One coordinator, five sub-agents,** all behind one transport-agnostic contract. Each agent runs
  in-process or over HTTP, chosen in `config/agents.json`.
- **Projects** carry a lifecycle state machine. The state decides which actions are allowed.

```
user ─▶ COORDINATOR ─┬─▶ text_to_bpmn ─────────▶ model.bpmn ─┐
        (intent,     ├─▶ petri_net_generator ◀───────────────┘─▶ model.pnml ─┐
         project,    ├─▶ regulatory_docs ──▶ library / Qdrant ─┐              │
         state gate, ├─▶ text_to_eflint ◀──────────────────────┘─▶ spec.eflint ┤
         routing)    └─▶ eflint_verifier ◀─── rules.qr (pasted by the user) ───┘─▶ verdict
                                  └─▶ external eFLINT model-checking service (Rust, :8100)
```

---

## 2. Agents at a glance

| Agent | In → out | Intents | Maturity |
| --- | --- | --- | --- |
| **coordinator** | chat message → routed action + project state | project management, `list_capabilities` | ✅ routes every registered intent |
| **text_to_bpmn** | process text → BPMN 2.0 + DMN 1.3 | `engineer_process` | ✅ Phases 0–5 of 10 |
| **petri_net_generator** | BPMN / IR / text → workflow net (PNML) | `generate_petri_net` | ✅ core done |
| **petriflow_generator** | BPMN / IR → Petriflow model (roles, decision forms) | `generate_petriflow` | ✅ core done; not yet run on an engine |
| **text_to_eflint** | regulatory text → executable eFLINT | `generate_eflint`, `validate_eflint` | ✅ generation + repair loop |
| **regulatory_docs** | documents → library + Qdrant vectors | `upload_document`, `find_documents`, `vectorize_document`, `list_vectorized`, `search_vectors` | ✅ in-process only |
| **ontology_mapper** | text → terms mapped to an ontology | `map_terms` (called by `text_to_bpmn`) | 🚧 stub |
| **eflint_verifier** | PNML + eFLINT + rules → verdict | `verify_eflint` | ✅ wraps the external service |

---

## 3. Coordinator

**Does**
- Classifies intent and extracts slots, with a structured LLM call or an offline keyword heuristic.
- Resolves the project (new, open or find similar), checks the action against the lifecycle, routes
  it through the `AgentRegistry`, applies the transition and saves the history.
- Splits pasted documents (BPMN, eFLINT, regulation blocks) off **in code**, so they never pass
  through the LLM.
- Reads agent manifests to build the classifier's allowed intents. A new agent only needs a config
  entry and a factory line.
- Provides a chat UI with a project sidebar, BPMN rendering, PNML and eFLINT downloads, and the
  allowed-action chips.

**Left to do**
- Semantic cache (`QdrantSemanticCache`): only the seam exists, and it can't be selected yet.
- Multi-turn clarification. Today the user re-sends the request with the answers.
- A generic multi-step workflow. The only automatic chain (BPMN → Petri net → verify) is hand-coded
  in `coordinator.py`.
- Use classifier confidence. The value is set but never read, and the LLM classifier always
  reports 1.0.
- Real authentication for `user_id`, and an optional database-backed `ProjectStore`.
- Resolve "the last document" style references. Documents must be named by id or title today.
- Run LLM routing with a real model. All routing tests use scripted responses.

---

## 4. text_to_bpmn

**Does**
- A staged pipeline: ingest (Markdown, text, PDF) → evidence anchored to its source → typed IR →
  deterministic BPMN/DMN with FEEL rules → validation
  against the OMG XSDs plus connectivity checks.
- Versions every artifact per run. Stored runs can be reloaded with no LLM call.

**BPMN subset covered** (control flow only; `pipeline/bpmn/model.py`)

| BPMN element | From IR | Notes |
| --- | --- | --- |
| `startEvent`, `endEvent` | `Start`, `End` | None-type only |
| `task` | `Activity` | Generic task, no user/service/manual types |
| `businessRuleTask` | `Decision` with thresholds | Linked to a DMN 1.3 table, placed before the gateway |
| `exclusiveGateway` / `parallelGateway` / `inclusiveGateway` | XOR / AND / OR | |
| `subProcess` | `Subprocess` | Collapsed, no children |
| `intermediateThrowEvent` | `Event`, `Message` | None-type, no event definitions |
| `sequenceFlow` | sequence, conditional, parallel, dependency, message relations | Conditions kept as source text |
| `collaboration` / `participant` / `lane` | actors | One pool, one lane per actor |
| BPMN DI | — | Automatic layout for bpmn-js |

- **In the IR but not rendered:** DataObjects and data associations, message flows (messages
  become plain events), temporal constraints (no timer events), exceptions (no boundary or error
  events).
- **Not supported:** event-based and complex gateways; boundary, timer, error, signal and
  compensation events; loop and multi-instance markers (loops are back-edges only); expanded
  sub-processes, call activities and multiple pools.
- Output is validated against the XSDs and marked `isExecutable="false"`.

**Left to do** (from `text_to_bpmn/IMPLEMENTATION_PLAN.md`)
- **Phase 6:** semantic and coverage validation (unmapped evidence, missing actors, unjoined
  branches).
- **Phase 7:** an independent critic and a bounded repair loop. Ambiguity becomes a clarification
  request.
- **Phase 8:** two-way provenance (sentence ↔ evidence ↔ IR ↔ BPMN) and SpiffWorkflow scenario
  simulation.
- **Phase 9:** a gold benchmark (10 categories), metrics and a regression command for CI.
- **Phase 10:** review states (`DRAFT → … → APPROVED`), an append-only audit log, PII redaction and
  local models.
- Render DataObjects and Messages. They are in the IR but not yet in the BPMN.
- Editing and saving BPMN in the UI. `TODO.md` lists it as done; check it against the current UI.
- **Open question:** which executable workflow format to target.

---

## 5. petri_net_generator

**Does**
- Four input paths: BPMN XML, the text_to_bpmn graph IR, text (LLM → process-algebra IR), and an
  edited IR.
- Deterministic IR → net compilation, hardened XML parsing and an allow-list. Unsupported BPMN is
  **rejected**, not silently dropped.
- Structural and workflow-net checks plus a bounded soundness check. Results come as PNML (stable
  IDs) and DOT.
- Returns `needs_clarification` with questions when the text is ambiguous.
- A viewer demo with a token game.

**Left to do**
- A multi-turn clarification loop through the coordinator.
- Sub-processes, intermediate and boundary events, message flows, and verified inclusive-gateway
  semantics.
- PNML compatibility with WoPeD and other tools (no layout graphics are emitted).
- An evaluation of the text → IR step with a real LLM.

---

## 6. text_to_eflint

**Does**
- An LLM drafts a structured spec (facts, duties, acts, scenarios) in which every declaration cites
  a **verbatim quote**.
- Code parses it, type-checks it, checks the quotes against the source, and runs the scenarios in
  a built-in simulator. It repairs up to 2 rounds and discards a repair that makes things worse.
- Reads its input from the `regulatory_docs` library by `document_id`, optionally narrowed to some
  sections.
- Optional FlintFiller semantic-role hints. It vendors the FLINT ontology and SHACL shapes.

**Left to do**
- Validate with the **official eFLINT interpreter**. The built-in simulator covers only the subset
  the generator emits.
- Report the DMI quality evaluation results. `TEST_TO_EFLINT_QA_EVAL.md` §3 is still empty.
- Handle large inputs. Over 60k characters is rejected, so it works one article at a time with
  `base_spec`.
- From `LEGAL_LABELING_PLAN.md` §4.6: plain-language explanations, extraction of preconditions and
  exceptions, and ensembling across models with disagreement flags.

---

## 7. regulatory_docs

**Does**
- A document library keyed by content hash, so re-uploads are idempotent. It reuses the
  text_to_bpmn loaders.
- Vectorization profiles defined in config (embedding model, chunking, Qdrant cluster and
  collection).
- Stable point IDs, so re-vectorizing overwrites instead of duplicating. Each point keeps full
  provenance (section, page, lines).
- Semantic search returns hits with their source locations.

**Left to do**
- **A contract `service.py`.** It is the only agent that can't run over HTTP yet.
- Use `search_vectors` to feed the semantic cache and the verification agents (RAG for
  text_to_eflint).
- End-to-end batching checks with OpenAI embeddings. Tests for the PDF loader and the embedder.

---

## 8. eflint_verifier

**Does**
- Wraps the external Rust/Clingo service: submit the job, poll with backoff, fetch the result,
  delete the job, and cancel on timeout.
- Returns `passed`, `failed` or `inconclusive` with counterexample or plan traces.
- Converts PNML to the service's stricter dialect and **reports the node renames**.
- Generates a default compliance check when no analysis is supplied.

**Left to do**
- **Draft qualification rules automatically.** An LLM would propose rules mapping process
  transitions to eFLINT acts, checked with the service's `validate` operation. This is the one
  missing link between a regulation and a verdict.
- Rules have to use the *renamed* transition names, which is fragile for the user.
- Verification is bounded only, and live tests are opt-in.

---

## 9. Data exchange: how agents communicate today

**Contract** (`agents/contract/`)
- `AgentRequest {intent, project_id, correlation_id, payload}` → `AgentResult {agent, intent,
  status, output, artifacts_ref, error}`.
- REST endpoints: `/agent/manifest`, `/agent/invoke_sync`, `/agent/invoke` + `/agent/jobs/{id}`,
  `/health`.
- The manifest is close to an A2A "agent card", with intents, descriptions and JSON Schemas.

**Three storage tiers** (`config/storage.json`)
- **Private:** `agents/<agent>/storage/`, one run folder per call. Only that agent may read it.
- **Shared hand-off:** `storage/projects/<project_id>/`, the coordinator-managed exchange area.
- **Shared services:** the document library and the Qdrant collections, used across projects.

**Artifact flow**

| Artifact | Produced by | Consumed by | Location |
| --- | --- | --- | --- |
| `model.bpmn` | text_to_bpmn | petri_net_generator | hand-off |
| graph IR (`ir.json`) | text_to_bpmn | petri_net_generator (`text_to_bpmn_ir`) | **private run folder** (developer tool only) |
| `model.pnml` / `model.pn` | petri_net_generator | eflint_verifier | hand-off |
| `spec.eflint` | text_to_eflint, or pasted | eflint_verifier | hand-off |
| `rules.qr`, `checks.analysis` | **pasted by the user** | eflint_verifier | hand-off |
| document text | regulatory_docs | text_to_eflint | library (by `document_id`) |
| vectors + provenance | regulatory_docs | search (future: cache, RAG) | Qdrant |
| verdict + witnesses | eflint_verifier | coordinator (lifecycle) | private run + project history |

---

## 10. Data exchange: what's needed ⚠

**Contract and transport**
- **Typed artifact payloads.** `output` is a free `dict`. Define shared, versioned schemas for BPMN,
  PNML, eFLINT and verdict artifacts, so consumers don't depend on each producer's internals.
- **Reference artifacts by URI.** `artifacts_ref` is an opaque run id. Make it a resolvable URI
  into the hand-off store, so remote agents can fetch by reference instead of receiving inline
  copies (PNML is already returned by reference above 1 MB).
- **Async jobs.** Every manifest declares `supports_async=False`, and the coordinator calls agents
  synchronously. Long LLM and model-checking runs need `invoke` + polling end to end.
- **HTTP parity.** `regulatory_docs` needs a contract service. Nothing has yet been shown running as
  separate services.
- **Idempotency and retries.** Add idempotency keys for non-idempotent generation calls, as the
  Petri net brief asks.

**Mismatches between agents**
- **Naming contract.** PNML node names are renamed for the verifier (`Submit request` →
  `submit-request`), and qualification rules must match the renamed names. The PNML adapter should
  own one canonical naming scheme for both sides.
- **Process ↔ norm mapping.** Qualification rules are the only verification input that no agent
  produces. A rules-drafting step is needed to join text_to_bpmn/Petri net output with
  text_to_eflint output.
- **Staleness and invalidation.** A new BPMN discards `model.pnml`, but a new `spec.eflint`
  overwrites the old one with no version kept, and stale rules aren't detected. Every hand-off
  artifact needs a version and a record of what it was derived from (hash of its inputs).
- **Clarification protocol.** `needs_clarification` (Petri net), `needs_review` (eFLINT) and
  `inconclusive` (verifier) are three ad-hoc shapes. Use one shared "question / uncertainty"
  result type that the coordinator can turn into a multi-turn exchange.

**Observability**
- **End-to-end tracing.** A `correlation_id` is created per call, but it isn't propagated or stored
  in the project history. Carry one trace id through every agent, and add cost and latency per call
  (OpenTelemetry).

**Federation** (needed later)
- Authentication, trust between organisations, data boundaries, remote discovery, and keeping
  provider keys out of payloads.

---

## 11. Project scoping: what a project is today

- **A project is one business process being engineered,** owned by one `user_id` (not
  authenticated). It holds a description, run references, history and the hand-off folder.
- **Lifecycle** (`config/project-states.json`):
  `INTENT_CAPTURED → DESCRIPTION_DRAFTED → MODEL_IN_PROGRESS → MODEL_READY_FOR_VERIFICATION →
  VERIFICATION_IN_PROGRESS → VERIFIED/VERIFICATION_FAILED → IMPLEMENTATION_GENERATED → TESTING →
  READY_FOR_DEVELOPMENT → DEPLOYED → RETIRED`.
- **Global actions:** `deleteProject`, and `reviseDescription`. A change in meaning sends the
  project back to `MODEL_IN_PROGRESS` and clears earlier verification.
- **In scope of a project:** the BPMN model, the Petri net, the eFLINT spec, the rules and analysis,
  and the verdicts.
- **Outside any project (shared):** the regulatory document library and the Qdrant collections.
  Uploads and vectorizations are only *noted* in the open project's history.
- **Derived views don't change state.** Petri net generation, eFLINT authoring and document
  operations only record history.

---

## 12. Project scoping: open issues ⚠

- **Partial gating.** The state machine gates modelling and verification only. Document, Petri net
  and eFLINT calls bypass it.
- **Unbuilt states.** `IMPLEMENTATION_GENERATED → … → DEPLOYED` have no agent behind them. There is
  no executable workflow generator and no test runner. The executable format is still undecided.
- **Project ↔ regulation link.** The project doesn't record which library documents or versions its
  `spec.eflint` came from. Add explicit project → document references, so that a change to a
  regulation can invalidate the verification.
- **One spec per project.** Several regulations (for example GDPR and a residence permit rule) can't
  be verified side by side. Decide whether a project holds a *set* of specs and rule sets.
- **Detecting changes in meaning.** `reviseDescription` invalidation depends on deciding whether
  semantics changed. Define what counts (actors, data, goals, risks) and who decides.
- **Finding similar projects.** This needs the semantic cache. It is also how duplicates would be
  avoided and existing projects reused.
- **Granularity.** Decide whether a project is one process, a process family, or a pilot use case
  (PAL, PT, SAS). FRAME pilots suggest a project may span several processes plus shared norms.
- **The FRAME T3.3 gap.** Projects model the *business process*, not the *agent workflow*. Making
  agent orchestration a modelled and verified project artifact would cover T3.3's compilation and
  compliance goals. A BPMN → Reo brief exists as a candidate formalism.

---

## 13. Cross-cutting backlog

- Review states and an append-only audit log across agents, not just text_to_bpmn.
- Policy enforcement at the point of invocation (which agent may do what with which data).
- Mark live tests (`@pytest.mark.live`) and pin the qdrant-client version to match the server.
- A CI step that installs the wheel and runs it.
- MCP exposure (FRAME T3.4 and the PT pilot scenario 2).
- Optional: an evaluation of CAMEL-AI as a provider (`docs/research/CAMEL_AI_EVAL.md`).

---

## 14. Suggested priorities

1. **Make hand-offs explicit:** versioned, typed artifacts with derivation records, and a
   canonical naming scheme for Petri net nodes and eFLINT rules.
2. **Close the verification loop:** LLM-drafted qualification rules checked with `validate`, so a
   regulation and a process reach a verdict without hand-written input.
3. **Define project scope:** the project → document/spec links, multiple specs per project, gating
   on every route, and the semantic cache.
4. **Shared clarification protocol** and multi-turn dialogue in the coordinator.
5. **Distributed operation:** a `regulatory_docs` service, async jobs, tracing and authentication.
6. **Quality:** text_to_bpmn Phases 6–9, the official eFLINT interpreter, and real-LLM evaluations.
7. **Downstream lifecycle:** choose the executable workflow format, then implementation, testing
   and deployment agents.
