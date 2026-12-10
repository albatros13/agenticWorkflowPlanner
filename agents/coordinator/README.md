# coordinator — the natural-language entry point

The coordinator is the single agent the user talks to. For every message it:

1. **recognises the intent** and extracts slots (structured LLM output, or a keyword heuristic
   when no API key is set);
2. **resolves the project**: new, open, or find similar (through the semantic cache);
3. **gates the action** through the project lifecycle state machine. A request that the current
   state forbids is *refused*, not executed;
4. **routes** the work to a sub-agent through the `AgentRegistry` (in-process or over HTTP, from
   `config/agents.json`);
5. **applies the state transition**, records the history, and persists the project.

The LLM only classifies; Python decides the control flow. Documents pasted into a message (a BPMN
model, or eFLINT-verification inputs in fenced code blocks) are split off **in code** before
classification and forwarded verbatim, never echoed through the LLM.

An active qualification conversation receives ordinary answers before intent classification.
Explicit commands for other tasks take precedence and pause that conversation.

## Intents

| Intent | What happens | Sub-agent |
| --- | --- | --- |
| `new_project` | Creates a project; with a description it moves to `DESCRIPTION_DRAFTED`. Similar projects are offered first. | — |
| `engineer_process` | Models a description as BPMN, or refines the model (`createModel` / `refineModel`). Without a project, one is created from the description. The BPMN is copied to the shared hand-off area. | `text_to_bpmn` |
| `generate_petri_net` | Builds a workflow Petri net. Source order: attached BPMN → description in the message (`Petri net for: …`) → the project's BPMN model → the project's description. A derived view: recorded in the history, no state change. Blocking ambiguities come back as questions. | `petri_net_generator` |
| `generate_petriflow` | Makes a Petriflow model of the attached BPMN, else of the project's BPMN model. Recorded in the history only. | `petriflow_generator` |
| `verify_eflint` | Verifies the process against an eFLINT specification (see below). | `eflint_verifier` (+ `petri_net_generator`) |
| `verify_model` | Delegates to `verify_eflint` when the project has an eFLINT spec; otherwise it is state-gated and reports that no verification agent is available. | — |
| `generate_eflint` | Formalises a regulation as eFLINT. Source order: pasted document → text after a colon → named library document → the message itself if long. A spec that passes its checks becomes the project's spec for `verify_eflint`; one that needs review never replaces it. Replacing the stored spec revises the project like an import or edit (back to `MODEL_IN_PROGRESS`), so earlier verification no longer applies; retired projects are refused. | `text_to_eflint` |
| `validate_eflint` | Checks a pasted spec, or the project's, and runs its scenarios. Stores nothing. | `text_to_eflint` |
| `converse_qualification` / chat `propose_qualification` | Asks about intended meanings and mappings, remembers answers, then displays validated rules for approval. | `qualification_proposer` |
| `upload_document` | Adds a pasted document to the library. | `regulatory_docs` |
| `find_documents` | Lists the library, or looks documents up by title, id or preview. | `regulatory_docs` |
| `vectorize_document` | Embeds a stored document into Qdrant, named by id or title, with an optional profile. An ambiguous name comes back as a question. | `regulatory_docs` |
| `list_vectorized` | Lists the documents in the profiles' Qdrant collections. | `regulatory_docs` |
| `search_vectors` | Semantic search over document content ("what does the GDPR say about consent?"). | `regulatory_docs` |
| `list_capabilities` | Lists the registered agents and what they do ("help"). Also part of the reply when a message isn't understood. | — |
| `open_project`, `project_status`, `list_projects`, `find_project`, `revise_description`, `delete_project` | Project management. `revise_description` with a semantic change invalidates prior verification. | — |

### Adding existing models

Select a project and use **Add eFLINT**, **Add Petri net**, or **Add BPMN** in the
**Project models** panel above the chat. Each button opens a popup form: choose a file
or paste its contents, then press **Save to project**. Files populate the editable source
field. No chat message, AI call, or conversation is involved. Saved model filenames appear
in the panel, and the corresponding button becomes **Replace**.

eFLINT accepts specification text; Petri nets accept PNML XML or textual `.pn` source;
BPMN accepts BPMN 2.0 XML. Paste raw source without Markdown fences. The file picker reads
the chosen local file in the browser and sends its contents, never a server-side path.
Files are limited to 2 MB; pasted source to 2 million characters. Errors remain in the form
without losing the source, and successful saves are reported in the panel.

Imports check nonempty content, well-formed XML and the expected model structure; textual
Petri nets must contain place and transition declarations. Full language validation and
verification remain separate operations. Imports require an owned, non-retired project and
shared storage.

A changed model replaces the current artifact, resets the project to `MODEL_IN_PROGRESS`, and
marks existing qualification rules stale. Changing BPMN clears the stored Petri net so it can be
regenerated. Adding a Petri net replaces the other net format while preserving BPMN. Changing eFLINT
clears its previous standalone property result. Re-adding identical content leaves artifacts and
lifecycle state unchanged. Active qualification conversations pause when models change; changed
models require `Start over` before continuing that conversation.

With eFLINT and a Petri net stored, use `Propose qualification rules`. If you added BPMN instead,
first use `Generate Petri net`. No preliminary verification request is needed.

### Discussing qualification rules

With a stored Petri net and eFLINT specification, say `Propose qualification rules`
and answer the model-specific questions in ordinary chat. Include constraints in the
opening message, ask for explanations, correct earlier answers, or defer a mapping.
The agent asks one focused question at a time; deferred mappings remain unresolved.
The final review shows rules, explanations, omissions and validation. Say `yes, use
these rules` to activate that exact proposal without another generation call. Approval
with corrections requests a revision. Partial proposals are allowed; empty or invalid
rules cannot become active. During questioning, `yes` only answers the current question.

Use `Pause`, `Resume qualification conversation`, `Cancel`, or `Start over`. Repeating
the proposal request resumes unfinished work, including after a coordinator restart.
Ordinary answers containing “verify” or “process” remain conversation answers. An explicit
command such as `Verify the model` pauses the conversation and runs that task. Changed
models or artifacts require restarting; concurrent answers cannot overwrite a newer revision.
All of this uses `POST /coordinator/message` and its existing response fields.

See [the qualification proposer](../qualification_proposer/README.md) for the conversation
contract, immutable storage, request limits and compatibility with saved proposals.

### Editing generated artifacts

Select a project, then describe a change to its current artifact:

```text
Change the eFLINT. Allow the subject to give consent repeatedly.
Change the BPMN: add a review step before approval.
Change the qualification rules: map completion to the registration event.
```

The coordinator loads the current handoff file. For eFLINT and BPMN, the owning agent finds
the matching successful run among the project's saved run IDs and reuses its original source,
structured model and scenarios/evidence. Instructions are stored separately from the original
source. New runs preserve earlier outputs. An imported artifact without matching generation
context cannot yet be edited this way.

Edits follow each artifact's generation policy: compiled BPMN becomes active even when
uncertainty notes or validation diagnostics remain; eFLINT keeps its existing checks and
automatic repair, and remaining errors prevent activation. Successful changes invalidate prior verification and mark existing
qualification rules as stale. BPMN changes also discard the old derived Petri net, which can be
generated again from the revised diagram. Reassess qualification rules before verification.

Qualification edits repair the active accepted proposal, or the latest saved draft if no rules
are active. Edits of active rules become active immediately, without a new acceptance step,
but only if they pass the same composition validation as acceptance; otherwise they stay drafts. Edits of drafts or older proposals stay drafts. To edit a particular proposal,
use `Repair qualification proposal <id>: <instructions>`. A proposal whose
model inputs changed must be proposed again. Manual rules without a saved proposal are not
automatically converted into proposals.

`Revise eFLINT properties <id>: <instructions>` likewise updates an active property set directly,
without starting model checking. Open questions do not block this update, but it must pass the
same compilation validation as acceptance; an empty, unrenderable or invalid result leaves the
active set unchanged and is saved as a draft. Use `Check eFLINT properties`
to run the updated set. For both agents, open questions do not block acceptance.
Attaching a different specification to `Propose eFLINT properties` replaces `spec.eflint` and,
like other artifact edits, invalidates earlier verification (`reviseDescription`).

The existing agent payloads accept `change_instructions`, `current_artifact`, and `run_ids` for
eFLINT/BPMN editing over either transport. No additional service or artifact registry is needed.

### Adding an agent

Add the agent to `config/agents.json` and its handler to `factory.py` (a remote `http` agent needs
only the config entry). Nothing else is required for the coordinator to reach it:

- `AgentRegistry.capabilities()` reads each agent's manifest, falling back to the config description
  for a remote agent that is down.
- The LLM classifier gets the available intents as its allowed values and is told what each one does
  from the manifest description. Agents that aren't available can't be chosen.
- The heuristic classifier recognises a new intent by its name at the start of a message
  (`summarize_document` from "summarize document ...").
- An intent with no dedicated handler is forwarded with `{text, ...slots}`, plus `attachments` and
  `bpmn_xml` if present.

Add a dedicated handler when the agent needs a specific payload, a readable reply, or lifecycle
transitions, and add routing guidance to `_GUIDANCE` in `intent.py` if the manifest description
isn't enough to tell it apart from similar intents. Dedicated handlers live in
`agents/coordinator/commands/` and receive the store, hand-off, registry and state machine
explicitly; agent packages never import the coordinator (`tests/test_architecture_boundaries.py`).
Domain decisions stay with the agent: the coordinator asks it (for example
`assess_eflint_properties`) instead of importing its models or renderers.

`config/agents.json` lists the intents chat can route to. Intents that only coordinator code calls
(previews, saved-run reads, manual or assessment steps) belong in the agent's manifest only; the
coordinator reaches them through the agent of its main intent.

### Regulatory documents

These commands are recognised only at the start of a message, so a process description that mentions
documents is still modelled as a process. Paste a document as a ```` ```regulation ````,
```` ```document ```` or ```` ```markdown ```` block, or after a colon. A block is split off in code
and never reaches the classifier; text after a colon is seen by it, so prefer a block for long
documents.

The chat doesn't accept file paths, so that a message can't make the server read files from its own
disk. Upload files through the `regulatory_docs` demo app.

The library is shared across projects. Uploads and vectorizations made from an open project are noted
in its history, with no lifecycle change.

### eFLINT verification

Triggered by verify / check / comply wording together with eFLINT / norm / regulation, or by an
attached eFLINT block. A search bound is read from phrases like "bound 12" or "within 12 steps".

- **Inputs** are pasted as fenced code blocks: ```` ```eflint ````, ```` ```qualification ````
  (rules mapping process steps to eFLINT acts/events), optionally ```` ```analysis ```` and
  ```` ```pnml ````/```` ```pn ````. They are saved in the project's hand-off folder, so
  "verify again" needs no re-upload.
- **No Petri net:** if the project has a BPMN model, the Petri net generator is called first.
- **Missing inputs:** the reply says what is missing and lists the process transition names and
  eFLINT acts/events to use in the rules.
- **Lifecycle:** a pass or fail on a project in `MODEL_READY_FOR_VERIFICATION` moves it to
  `VERIFIED` or `VERIFICATION_FAILED`. In any other state the check is only recorded in the
  history.
- **Counterexamples:** chat shows a selectable sequence diagram and a single `.eflint`
  scenario download. Qualification products have linked Petri-net/eFLINT lanes. Project checks
  then receive concise, cached LLM advice about process/qualification changes; standalone
  eFLINT checks receive an explanation only. No edits are applied. Advice uses the saved
  verification inputs and is marked outdated when relevant project artifacts change.

See [`agents/eflint_verifier/README.md`](../eflint_verifier/README.md).

## Project lifecycle

States and allowed actions come from `config/project-states.json`:

```
INTENT_CAPTURED → DESCRIPTION_DRAFTED → MODEL_IN_PROGRESS → MODEL_READY_FOR_VERIFICATION
  → VERIFICATION_IN_PROGRESS → VERIFIED → IMPLEMENTATION_GENERATED → TESTING
  → READY_FOR_DEVELOPMENT → DEPLOYED → RETIRED
```

`deleteProject` and `reviseDescription` apply from any state. Every response reports the current
`state` and its `allowed_actions`. See `docs/planning-instructions/coordinator/PROJECT_STATE_MANAGEMENT.md`.

## Code layout

| Path | Role |
| --- | --- |
| `intent.py` | Intents, `HeuristicIntentClassifier`, `LLMIntentClassifier` (structured output), and in-code extraction of pasted BPMN / verification artifacts. |
| `coordinator.py` | Orchestration: intent → project → state gate → route → persist. |
| `factory.py` | `build_coordinator()`: wires the handlers, registry, state machine, store, cache and classifier from config and environment. |
| `service.py` | FastAPI app and chat UI. |
| `handoff.py` | `ModelHandoff`: per-project artifacts in the shared area (`storage/projects/<id>/`): `model.bpmn`, `model.pnml`, `model.pn`, `spec.eflint`, `rules.qr`, `checks.analysis`. A new BPMN model discards the stale `model.pnml`. |
| `projects/` | `Project` model and the pluggable `ProjectStore` (JSON on disk by default). |
| `state/` | Data-driven state machine. |
| `cache/` | `SemanticProjectCache`: a no-op default plus a Qdrant skeleton (deferred). |
| `static/index.html` | Chat UI. |

## HTTP API and chat UI

```bash
uv run uvicorn agents.coordinator.service:app --port 8000   # port from COORDINATOR_PORT when run as a module
```

Open **http://localhost:8000/** for the chat UI. It has a chat window, a project sidebar
(select / delete / new) with lifecycle states, inline BPMN rendering with validation badges and a
download button, Petri net badges with a **Download .pnml** button, and the active project's
`allowed_actions` as chips.

| Endpoint | Purpose |
| --- | --- |
| `POST /coordinator/message` | Main entry point: `{text, user_id?, project_id?}` → `{reply, intent, project, state, allowed_actions, agent_result, similar, needs_input}`. |
| `POST /coordinator/projects/{id}/artifacts?user_id=` | Import one model from the UI: `{kind: "eflint" / "petri_net" / "bpmn", source}`. Returns a coordinator response; invalid inputs return 400, missing/unowned projects 404. |
| `POST /coordinator/projects/{id}/compare?user_id=` | Compare two of the project's models: `{kind: "bpmn" / "petri_net" / "petriflow", refs?, explain?}`; by default the last two. |
| `GET /coordinator/projects?user_id=` | List a user's projects. |
| `GET /coordinator/projects/{id}?user_id=` | Project detail: state, runs, history, and `artifacts` with the saved filename (or null) for each model type. |
| `DELETE /coordinator/projects/{id}?user_id=` | Delete a project and its hand-off folder. |
| `GET /health` | Health check. |

```bash
curl -s localhost:8000/coordinator/message -H 'content-type: application/json' -d '{
  "text": "The family physician assesses the IPSS. If improvement is at least 25% continue treatment, otherwise refer back to the urologist.",
  "user_id": "you@example.com"
}'
```

## Configuration

| Var | Default | Purpose |
| --- | --- | --- |
| `AGENTS_CONFIG` | `config/agents.json` | Agent registry. |
| `PROJECT_STATES_CONFIG` | `config/project-states.json` | Lifecycle spec. |
| `PROJECTS_DIR` | `agents/coordinator/storage/projects` | Project store location. |
| `HANDOFF_DIR` | `storage/projects` | Shared per-project artifacts. |
| `SEMANTIC_CACHE` | `noop` | `noop` \| `qdrant` (qdrant deferred). |
| `DEFAULT_USER_ID` | `default` | User when a request has no `user_id`. |
| `COORDINATOR_PORT` | `8000` | Port when started with `python -m agents.coordinator.service`. |

The LLM classifier is used when `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` is set; otherwise the
heuristic classifier runs fully offline.

## Storage

Projects are saved under `storage/projects/<user_id>/<project_id>.json` (see
[`storage/README.md`](storage/README.md)).

## Tests

`tests/coordinator/` (state machine, project store), `tests/test_coordinator.py`,
`tests/test_coordinator_service.py`, `tests/test_coordinator_petri_net.py`,
`tests/test_coordinator_eflint.py` and `tests/test_coordinator_capabilities.py`, all offline.

The workbench checks are `tests/coordinator/test_workbench.py` and
`tests/coordinator/test_workbench_ui.py`. The second uses Chrome/Chromium, its DevTools pipe and
scripted HTTP responses to check desktop and narrow layouts, keyboard interaction, drafts, and both
verification flows. FastAPI/HTTP tests need local sockets; a sandbox that blocks socket creation
can stall TestClient. Real model generation and checker availability depend on the configured
external services.

Standalone eFLINT properties can be described with `Propose eFLINT properties: <requirements>`.
Review the returned LTL, then use `Accept eFLINT properties <id>` to check it. Use
`Check eFLINT properties` to rerun the accepted set. See the
[property author guide](../eflint_property_author/README.md) for revision, downloads,
finite-trace semantics and configuration. These checks require only the specification
and do not change the process-verification lifecycle.

## Three-tab workbench

Open `/workbench` on the coordinator service (the chat remains at `/`). Both interfaces
use the same user/project store and active artifacts. The workbench's User field starts
with the same `you@example.com` convention as the chat; select the same user to see its
existing projects. There is no new authentication or deployment service.

The three tabs are **Normative**, **Physical**, and **Qualification**. The workbench fills
the viewport; panels and overlays scroll internally. Narrow screens switch between paired
panes. The toolbar menu contains New project, User, Refresh, and Open chat. Legal/process
text can be uploaded as UTF-8 `.txt`/`.md` through each editor's menu. Manual
model saves reuse the existing import checks; saving eFLINT is not a compilation result.
Generation invokes the existing coordinator handlers. Successful eFLINT and BPMN generation
activate their output under the existing policies. BPMN translation receives the saved XML.
BPMN and PNML diagrams render automatically, with a model toggle and imports/downloads in
the model menu. Imports remain draft previews until Save; Discard restores the active model.
Existing source drafts remain persisted buffers. The Description drawer holds process text
and explicit generation controls. PNML preview uses the Petri-net agent's existing view
builder; textual `.pn` models remain usable for qualification and checks without a diagram.

Property generation produces a reviewable document. Uploaded or edited LTL is validated
without an LLM or AST conversion, preserving its exact text and generation-provenance
reference. **Properties & checks** opens Author, Results, and History views.
**Save properties** validates and activates the document without running a check.
**Check properties** uses the saved source and reviewed bound (including zero). The chat's
`Accept eFLINT properties` still activates and checks. **Check compliance** explicitly uses
`compliance-check`, ignoring `checks.analysis` for that workbench action.

Qualification keeps the conversation and rules side by side. During questioning, the current
prompt is shown once, with context and the full original message available on demand.
Numbered/bulleted questions and separate question sentences become individual answer steps.
**Back** and **Next** retain each answer locally; **Send answers** submits the complete set
with each question paired to its answer, using the existing conversation endpoint. Navigation
does not invoke an agent. Code examples and answer-choice lists remain grouped with their
question; **Reply freely** is available for explanations or messages that do not split well.
Partial answers survive refresh, project switching, and reloads on the same device. They are
scoped to their conversation revision, so a new round cannot inherit the previous answers.
Transcript content uses safe text formatting. A reviewable proposal
exposes **Use these rules**; current active rules expose **Check compliance**, which opens
a dialog with an explicit check action, bound, inputs, results, and compliance history.
Both verification flows retain counterexample inspection, downloads, optional advice, and
outdated-result indicators. Drawers preserve drafts and remain closable during requests;
closing an overlay does not cancel or retry an operation.

Editor buffers persist immediately in browser storage, with debounced project draft saves.
Drafts never replace active artifacts. Dirty buffers survive tab/project changes and refresh;
changed saved sources are marked as outdated. Explicit saves/actions support expected
revision checks and return HTTP 409 on a mismatch. Operations are synchronous, prevent
repeat submissions in the page, and do not automatically retry after a lost connection.

The backend additions are an adapter over existing operations, authoring-state reads/writes,
manual LTL/activation support, and read-only agent capabilities for previews and saved runs.
The generators and lifecycle engine remain in place. Slow agent calls (generation, edits,
Petri-net translation, verification and property checks) read their inputs together with a
snapshot of the description, legal text, lifecycle state and saved models, run without locks,
and commit only if that snapshot is unchanged, under the project lock and then the hand-off
lock. Otherwise newer work from another tab or client is kept and the result is returned as a
draft ("Saved as draft; project changed") with its run reference; the workbench shows it as an
inactive generated draft. A project deleted meanwhile is never recreated, and one retired
meanwhile never has its artifacts or lifecycle state changed (a result that was not applied is
still recorded in its history). Models attached to a verify or property message, and Petri nets
built from a message's own BPMN or description, replace the stored model as an import does:
derived results are discarded and earlier verification no longer applies (except in
MODEL_READY_FOR_VERIFICATION, where the verification that follows checks exactly those inputs).
These locks are in-process: run one coordinator worker per storage directory. Historical
outcomes have freshness metadata; older runs lacking that metadata are conservatively shown as
outdated.

### Workbench API

All project endpoints use the existing `?user_id=…` ownership convention.

| Method and path | Purpose |
| --- | --- |
| `POST /coordinator/projects` | Create a named project, optionally with `description`; normative-only projects are supported. |
| `GET /coordinator/projects/{id}/workbench` | Saved authoring text, drafts, sources/revisions, proposals, transcript, and readiness. |
| `PATCH /coordinator/projects/{id}/workbench` | Save `legal_text`, `description`, or editor `drafts`; no agent calls. |
| `GET /coordinator/projects/{id}/artifacts/{kind}` | Allowlisted source and revision (`eflint`, `bpmn`, `petri_net`, `ltl`, `qualification`). |
| `POST /coordinator/projects/{id}/artifacts` | Existing model import, with optional `expected_revision`. |
| `POST /coordinator/projects/{id}/actions` | Allowlisted direct action; bypasses intent classification and conversation interception. |
| `POST /coordinator/projects/{id}/petri-net-preview` | Read-only preview of supplied/saved PNML. |
| `GET /coordinator/projects/{id}/verification` | Project-owned verification history. |
| `GET /coordinator/projects/{id}/verification/{run_id}` | Saved outcome and checked inputs. |

Actions are `generate_eflint`, `validate_eflint`, `generate_bpmn`, `translate_bpmn`,
`generate_properties`, `prepare_properties`, `activate_properties`, `check_properties`,
`check_compliance`, and `qualification`. Qualification commands are `start`, `answer`,
`pause`, `resume`, `restart`, `cancel`, and `accept`. The OpenAPI schema documents each
action's parameters; `expected_revisions` is optional. Agent results retain the shared
`CoordinatorResponse`/`AgentResult` structure, including errors and diagnostics.

Draft state is in the handoff's `workbench.json`. Model sources continue to use their
existing files. Saved verifier outcomes are linked to project-owned runs and can be
reopened through local or HTTP agent transports. BPMN and PNML diagram libraries load
from the same public CDNs as the existing demos; a load failure preserves the model buffer
and leaves import, download, Save/Discard, and an explicit diagram reload available.
