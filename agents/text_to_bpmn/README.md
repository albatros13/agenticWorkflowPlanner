# text_to_bpmn — natural-language process text → BPMN 2.0 (+ DMN 1.3)

The `text_to_bpmn` agent compiles a process description (for example a clinical guideline) into a
schema-valid BPMN 2.0 model, plus DMN 1.3 decision tables when the text contains decision logic.
It treats the text as **evidence**: an LLM extracts source-anchored statements and interprets them
into a typed intermediate representation (IR). Code, not the LLM, then compiles the IR to XML. Every
task and decision in the model can be traced back to the line or page it came from.

- **Intent:** `engineer_process` (payload: `text`, optional `process_name`, `map_terms`).
- **Intent:** `compare_bpmn` (payload: `run_ids` of two stored runs, or `bpmn_a` and `bpmn_b` as XML;
  optional `explain`): compares two models, see [Comparing models](#comparing-models).
- **Intent:** `discuss_process` (payload: `run_id`, `message`, optional `version`): answers a question
  about a stored model or changes it, see [Asking about and changing a model](#asking-about-and-changing-a-model).
  Not routed from the coordinator's chat.
- **Registered:** in-process in `config/agents.json`; the coordinator routes process descriptions
  and "refine the model" requests to it.
- **Run instructions:** [`RUN.md`](../../RUN.md).

## The pipeline (`pipeline/`)

1. **Ingestion & evidence extraction** (`ingestion/`, `evidence/`): loads Markdown, plain text or
   PDF, splits it into section-aware chunks, and has the LLM extract atomic statements, each
   anchored to its source location.
2. **Intermediate representation** (`ir/`, `logic/`): the LLM interprets the evidence into a
   Pydantic model of the process: actors, elements, relations and thresholds. Mistakes in the
   LLM's answer, such as an unknown status or a connection to a missing element, are repaired or
   left out, with a warning above the diagram (`model_warnings` in the output). Elements that are
   not backed by extracted evidence are marked `AMBIGUOUS`. A change of a model is refused if steps or connections would be lost.
3. **Deterministic compilation** (`bpmn/`, `dmn/`): renders the IR into BPMN 2.0 (with automatic
   layout) and DMN 1.3, with FEEL rules generated from the textual conditions. There is no direct
   LLM-to-XML path.
4. **Validation** (`validation/`, `schemas/`): validates against the bundled OMG BPMN 2.0 / DMN 1.3
   XSDs and checks graph connectivity.

Other parts of the package:

- `llm/`: the provider-agnostic LLM interface (`LLMProvider.generate_json`, structured output
  only). `AnthropicProvider` / `OpenAIProvider` are thin adapters over the repo-root `api/`
  package, and `ScriptedLLMProvider` is the offline mock used by the tests. `LLM_PROVIDER=auto`
  (default) picks a provider from whichever API key is set. The other agents reuse this layer.
- `retrieval/`: an in-memory index over the chunks (Guideline Step 2 retrieval tests).
- `config.py`: environment-backed settings and the dependency-free `.env` loader.

## Agent, service and demo

| File | Role |
| --- | --- |
| `agent.py` | `TextToBpmnHandler`: runs the pipeline behind the agent contract. It is configured with an LLM `provider` or a `provider_factory` (default: `select_provider` from `shaping.py`). |
| `shaping.py` | Provider selection and the response `resources` (evidence, IR, term mappings, model) shown in the UIs. |
| `service.py` | Standalone contract service, port 8120 (`TEXT_TO_BPMN_PORT`): `/agent/manifest`, `/agent/invoke_sync`, `/agent/invoke`, `/agent/jobs/{id}`, `/health`. |
| `compare.py` | Compares two BPMN models (`compare_bpmn`, no LLM) and has the LLM explain the result (`explain_comparison`). |
| `terms.py` | Calls the ontology mapping agent, see [Mapping terms](#mapping-terms-to-an-ontology). |
| `chat.py` | The chat about a stored model: one LLM call answers, or turns the request into a change. |
| `versions.py` | The versions of a run's model (undo, redo, clone) and its conversation. |
| `runs.py` | Reads stored runs back: `list_runs()` and `load_run(run_id)`, which returns the same payload as a fresh generation. |
| `uploads.py` | Checks a BPMN model that the user uploads, and stores it as a run. |
| `demo/` | Demo UI on port 8080, a thin shim over the agent. It shows the text of an uploaded .txt, .md, .pdf, .doc or .docx file for review (`POST /api/extract_text`; `.doc` needs LibreOffice, catdoc or antiword installed), checks that the text can be processed (readable, not too short or long), optionally asks the LLM first whether it describes a process (the Precheck box, `POST /api/precheck`), generates new diagrams (`POST /api/generate`) and shows stored ones (`GET /api/runs`, `GET /api/runs/{run_id}`; the bin button deletes one), rendering the BPMN with bpmn-js. **Max output tokens** limits one model answer (default 16000, or `TEXT_TO_BPMN_MAX_OUTPUT_TOKENS`); raise it if a run reports truncated output. |

The result `output` contains `run_id`, `provider`, `bpmn_xml`, `dmn_xml`, `resources`, and
`validation` (`bpmn_valid`, `bpmn_errors`, `dmn_valid`, `connectivity_ok`,
`connectivity_errors`).

## Mapping terms to an ontology

With `map_terms: true` (in the demo: a tick box), the terms in the source text are also mapped to a standard
ontology, by the [`ontology_mapper`](../ontology_mapper/README.md) agent. **That agent is a stub, so this
does not work yet:** the model is made as usual, and `term_mapping_error` in the output says why the terms
were not mapped. The option is off by default and is not available in the coordinator's chat.

Mappings are notes: they never change the model. They are in `resources.term_mappings`, and stay with
the run, also when its model changes. Mappings that older runs made with the former built-in list
of terms (`terminology.json`) are ignored.

## Storage

Each run is saved under `storage/runs/<run_id>/` (override with `RUNS_DIR`): `chunks`, `evidence`,
`ir`, `bpmn` and `dmn`, and `term_mappings` if terms were mapped. Re-saving an artifact creates a new version
(`<name>.v<n>.json`), and `<name>.json` always points at the latest one. After a model is
generated, the coordinator copies the BPMN XML to the shared hand-off area
(`storage/projects/<project_id>/model.bpmn`) for downstream agents such as the Petri net
generator.

## Decisions in the diagram

Clicking a decision (the gateway, or the task before it that evaluates the decision) shows its
decision table, read from the DMN. Units are in the column headings ("PSA (ng/mL)"); the cells are
plain numbers, so that the table can be executed. A decision without one (the source gives no thresholds, or the
diagram was uploaded) shows the conditions on its outgoing flows instead. The generator calls the
task that evaluates decision *X* "Evaluate X"; the demo sets *X* in another font, so that
"Evaluate *Evaluate treatment*" does not look like a mistake.

## Uploading a diagram

**Upload BPMN** in the demo checks a `.bpmn` / `.xml` file and shows it; **Add to stored diagrams**
then stores it. It must be valid BPMN 2.0 and contain a drawing (BPMN DI). A flow that is not well
connected is only a warning. A stored upload can be viewed, asked about, compared, copied and
converted to a Petri net, but not changed by chat: that needs the IR, and only the BPMN is known.
(API: `POST /api/check_bpmn?name=`, `POST /api/runs`.)

## Viewing stored diagrams

The demo's **Stored diagrams** panel lists the runs saved in `storage/runs/` (or `RUNS_DIR`) that
have a BPMN model, newest first. Click one to show it exactly like a fresh result: the diagram,
validation badges, extracted resources, DMN tables, and the original source text ("Copy to input"
lets you edit it and generate a new run). `/?run=<run_id>` opens a run directly, and the list
refreshes after each generation.

No LLM is involved. `runs.py` reads the stored `bpmn.json` / `dmn.json` for the diagram, rebuilds
the resources from the stored evidence, IR and term mappings, rebuilds the process graph from the IR
(deterministic code), and re-runs the validation. A reloaded run is identical to the agent's
original response. If a run written by an older pipeline version doesn't match today's models, the
diagram is still shown, and a warning says which parts could not be read.

## Asking about and changing a model

Below the diagram is a chat about it. A question is answered from the model and its source text. A
request for a change revises the model and reports what really changed, which is computed by comparing
the models rather than taken from the LLM. If the result is not valid, the model stays as it was.

Each change makes a version **within the run**. **Undo** / **Redo** step through them, and the
**Versions** list shows any of them or saves it as a new stored diagram (its own run, with a history
of its own). No version is ever discarded: a change after an undo starts a branch.

On disk, `history.json` records which artifact files (`ir.v2.json`, …) make up each version, and
`chat.json` the conversation. The unversioned files (`bpmn.json`, …) are always the version shown, so
that is what the comparison and other tools read. A project of the coordinator keeps the copy it
has, and can still be revised there whatever version is shown.

API: `POST /api/runs/{id}/chat` (`message`, `version`), `/version` (`version`, `base`) and `/clone`
(`version`, `name`). A request that is based on an outdated version gets status 409.

## Comparing models

The demo's **Compare models** tab takes two stored models and draws both. Red marks what the other
model lacks, orange what it has differently (name, type, actor or condition). Underneath are the
mismatched and matched elements, connections and actors; click a row to find it in the diagrams.
**Explain differences with AI** has the LLM summarize them. `/?compare=<run_id>,<run_id>` opens a
comparison directly (API: `GET /api/compare?a=&b=`, `POST /api/compare/explain`).

Two runs rarely use the same ids or wording for the same step, so `compare.py` pairs elements of the
same sort in passes: the same id (only if the ids evidently come from one model), a similar name, the
only start or end left, and the same place in the process. The comparison covers the BPMN, not the
DMN tables.

## Running

```bash
uv sync --extra text_to_bpmn                                     # or: cd agents/text_to_bpmn && uv sync
uv run uvicorn agents.text_to_bpmn.demo.main:app --port 8080     # demo UI
uv run uvicorn agents.text_to_bpmn.service:app   --port 8120     # contract service
```

To use the standalone service from the coordinator, set
`"transport": "http", "base_url": "http://localhost:8120"` for `text_to_bpmn` in
`config/agents.json`.

## Tests

`tests/text_to_bpmn/` (67 tests, including `test_stored_runs.py`) and `tests/test_coordinator*.py`, all offline with the scripted
provider. The sample guidelines in `tests/text_to_bpmn/fixtures/` cover a smoke case
(`smoke_bph.md`) and six constructs: sequence, XOR decision, parallel (AND), temporal
constraints, exception, and ambiguous language.
