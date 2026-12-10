# petriflow_generator — BPMN → Petriflow model

Turns a BPMN model into a [Petriflow](https://github.com/netgrif/petriflow) model: a Petri net whose
steps have roles and forms, which the Netgrif platform can run. Deterministic; no LLM.
Design and background: [PLAN.md](../../docs/planning-instructions/bpmn_to_petriflow/PLAN.md).

- **Intent:** `generate_petriflow`, in-process in `config/agents.json`. In the coordinator's chat:
  *"Generate Petriflow"*, with a BPMN model in the message or in the project.
- **Not yet tried on a Netgrif engine.** The models conform to the official schema and Netgrif's own
  JavaScript library reads and plays them; their actions have not been run.
- eFLINT verification checks the PNML net of the [Petri net generator](../petri_net_generator/README.md),
  not this model.

## What becomes what

| BPMN | Petriflow |
| --- | --- |
| Task (any type), empty sub-process | Transition, with a place in front of it |
| Lane | Role. Tasks in no lane (or in "Unassigned") get the role "Staff", with a warning |
| Exclusive gateway, splitting | Step with a form on which a person chooses the branch. Without a lane: done by whoever did the step before |
| Exclusive gateway, merging | Automatic step; the branches share its place |
| Parallel gateway | Automatic step; when joining, one place per incoming flow |
| Start, end and throw events | Automatic steps; the start's place holds the token |

A condition is only the label of its branch: it is not evaluated. Anything else (inclusive and
event-based gateways, boundary and catching events, sub-processes with content, loops, message flows,
several processes) is an **error**, never left out. So are zero or several start events.

## Validation

- The model must conform to the bundled [schema](schema/README.md).
- **Soundness:** all reachable states are explored, with every choice. It reports a step that waits for
  something that never comes (a parallel join of alternatives), endless loops and steps that never run.
  `passed` only if everything was explored. A model that fails is still saved, with the findings.

## Running

```bash
uv run uvicorn agents.petriflow_generator.demo.main:app --port 8230     # demo
uv run uvicorn agents.petriflow_generator.service:app --port 8220       # service: POST /generate, agent contract
uv run python -m agents.petriflow_generator.from_bpmn_run [<run_id>] [--out models/]   # command line
```

**Request:** `bpmn_xml` or `text_to_bpmn_ir`; optionally `input_type`, `model_name`, `source_run_id`.
**Response:** `status`, `process_name`, `model_summary`, `validation`, `warnings`, `errors`, `petriflow`
(the XML), `petriflow_ref`, `source_run_id`, `source_sha256`.

The **demo** generates models from saved BPMN models, lists, deletes, uploads, plays and compares them.
It loads `@netgrif/petriflow`, `@netgrif/petri.svg` and `svg-pan-zoom` from a CDN, so it needs internet;
models are not sent anywhere. To edit one, download it and open it in the Netgrif Builder.

| Variable | Default | |
| --- | --- | --- |
| `PETRIFLOW_RUNS_DIR` | `storage/runs` | saved models |
| `PETRIFLOW_PORT` | 8220 | service port |
| `PETRIFLOW_MAX_INPUT_BYTES` | 2000000 | size of a model |
| `PETRIFLOW_MAX_STATES`, `PETRIFLOW_SOUNDNESS_TIMEOUT_S` | 20000, 5 | limits of the soundness check |

## Code layout

| File | Role |
| --- | --- |
| `compiler.py` | BPMN → model |
| `model.py` | The model; reading and writing Petriflow XML |
| `validation.py` | Soundness check |
| `generator.py` | Request → compile → validate → save |
| `agent.py`, `service.py`, `schemas.py`, `config.py` | Agent contract, HTTP service, request/response, limits |
| `uploads.py`, `compare.py`, `from_bpmn_run.py` | Uploaded models, comparison, command line |
| `demo/` | Demo; `static/net.js` draws and plays |

## Not built yet

Rules from DMN, timers, inclusive gateways, a test on the Netgrif engine, data fields on task forms
(phases 3–5 of the plan).
