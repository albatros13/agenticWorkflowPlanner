# eflint_verifier agent

Verifies a process (Petri net) against an eFLINT specification by calling the **external**
eFLINT model-checking webservice (`eflint-model-checking`, started with
`cargo run -p eflint-webservice`, default `http://127.0.0.1:8100`). The coordinator calls it when a
user asks to verify a process against an eFLINT spec.

## The agent

- The service has its own job API. `eflint_verifier` is an agent that calls it over HTTP. The agent submits the job, polls with backoff, fetches
  the result, then deletes the job. If a job runs longer than the wait timeout, it cancels it.
- It returns one verdict (`passed` / `failed` / `inconclusive`), the outcome of each property, and
  the first counterexample or plan as a list of steps. A found counterexample is a successful call
  with verdict `failed`. A real error (service unreachable, request rejected, compile error,
  timeout) is a failed call.
- If no analysis is supplied, it generates a compliance check over all Petri-net transitions
  ("no violation within the bound").
- Each run is saved under `agents/eflint_verifier/storage/runs/<id>/`.
- It also has a standalone service like the other agents
  (`uvicorn agents.eflint_verifier.service:app --port 8300`).
- Settings come from environment variables: `EFLINT_VERIFIER_URL` (default
  `http://127.0.0.1:8100`), plus `EFLINT_VERIFIER_WAIT_TIMEOUT_S` and `EFLINT_VERIFIER_MAX_STATES`.
- It's registered in `config/agents.json`, `config/storage.json` and
  `agents/coordinator/factory.py`, and has an `eflint_verifier` extra (httpx).

## Running

**1. Start the external service** (default `http://127.0.0.1:8100`; options after `--` include
`--port`, `--bind`, `--workers`). If it runs elsewhere, set `EFLINT_VERIFIER_URL` (e.g. in `.env`).

```bash
cd <path-to>/eflint-model-checking
cargo run -p eflint-webservice
```

For the opt-in engine tests, build it with
`CMAKE_POLICY_VERSION_MINIMUM=3.5 cargo build -p eflint-webservice -p clingo-runtime --features clingo/static-linking`
(the CMake setting is needed for newer CMake with the bundled Clingo) and start
`target/debug/eflint-webservice --bind 127.0.0.1:8100`.

**2a. Through the coordinator** (the agent runs in-process). Open a project, or start without one,
and paste the inputs as fenced code blocks:

````text
Verify the process against this eFLINT specification, bound 10:
```eflint
Fact recorded Identified by String.
Event register Holds when True Creates recorded("case").
```
```qualification
Sequence
    begin, finish
Qualify as
    register.
```
```pn
place ready = 1
place active
place done
transition begin: ready -> active
transition finish: active -> done
```
````

Without a ```` ```pnml ```` / ```` ```pn ```` block, the project's Petri net is used, or one is
generated from its BPMN model. Without an ```` ```analysis ```` block, the verifier checks that no
normative violation occurs within the bound. The inputs are kept with the project, so
*"verify against the eFLINT spec again"* reuses them.

**2b. As a standalone service** (`uv run uvicorn agents.eflint_verifier.service:app --port 8300`,
or `uv run python -m agents.eflint_verifier.service` with the port from `EFLINT_VERIFIER_PORT`):

```bash
jq -n --rawfile pn process.pn --rawfile norms norms.eflint --rawfile rules rules.qr \
  '{physical: {language: "petri-net", source: $pn},
    normative: {language: "eflint", source: $norms},
    qualification: $rules, options: {max_states: 10}}' \
  | curl -s -X POST localhost:8300/verify -H 'Content-Type: application/json' -d @- \
  | jq '{verdict, operation, summary, renamed}'
```

Payload fields:

- `physical` (required) and `normative`: `{language: "petri-net" | "eflint", format?: "pn" | "pnml",
  source, dependencies?}`. The Petri net format is detected when omitted. `normative` and
  `qualification` go together.
- `qualification`: the rules mapping process transitions to eFLINT acts/events/facts.
- `analysis`: `Property` / `Compliance-checking` / `Plan` declarations. When omitted, a compliance
  check over all transitions is generated.
- `operation`: `auto` (default: chosen from the analysis), `model-check`, `compliance-check`,
  `plan`, `run`, `explore` (with `scenario`), `validate` or `compile` (with `target`).
- `options`: `max_states` (search bound, default 30), `all`, `verbose`, `timeout_seconds`.
- `normalize_pnml` (default `true`): convert PNML to the service's profile and naming rules.

The response has `verdict` (`passed` / `failed` / `inconclusive`), `summary`, `properties`
(outcome, bound and witness steps for each property), the `analysis` that was submitted,
`renamed` (Petri net names changed for the service) and the raw service result. `POST /verify`
returns HTTP 502 when the external service fails or cannot be reached. The service also exposes the
shared agent contract (`/agent/manifest`, `/agent/invoke_sync`, `/agent/invoke`, `/health`).

Runs are saved under `agents/eflint_verifier/storage/runs/<run_id>/` (override with
`EFLINT_VERIFIER_RUNS_DIR`). Polling and limits: `EFLINT_VERIFIER_WAIT_TIMEOUT_S` (default 300),
`EFLINT_VERIFIER_MAX_STATES` (default 30), `EFLINT_VERIFIER_REQUEST_TIMEOUT_S`,
`EFLINT_VERIFIER_POLL_INTERVAL_S`.

## Counterexamples in coordinator chat

Both composed checks and standalone property checks request `options.verbose=true`.
Each `properties[].traces[]` preserves `physical`, `normative`, and `product`, plus
`replay_eflint` or a short `replay_unavailable` reason. The existing `witness` list remains
available for concise and verbose service results. Old concise results require a new check
to obtain state details.

Chat displays linked model lanes, intermediate normative states, simultaneous inputs,
and reported violations. Selecting a state or input opens its observations. The single
`.eflint` download contains the checked specification and executable scenario; for a product,
it replays the normative execution. Initialization is retained once, analysis start inputs
are included, and simultaneous labels use a statement group. Imported specifications are
not exported as incomplete single files.

After rendering, project chat automatically invokes `explain_counterexample` through
`POST /coordinator/projects/{project_id}/verification/{run_id}/advice` with
`property_index` and `trace_index` (both default to zero). The agent capability takes those
indices plus `run_id`, and the enclosing `AgentRequest.project_id` must match the saved run.
The coordinator checks project/run ownership and flags advice for earlier inputs.

Advice uses the saved request and result, is cached per counterexample, and makes at most
one structured provider call per uncached request. It gives a short explanation and up to
three unverified process/qualification suggestions with source references. Standalone eFLINT
gets an explanation only. Advice never edits artifacts or changes verification status.
Missing providers and oversized inputs leave the diagram and export usable. Provider access
is optional and uses the existing shared LLM configuration; a separate verifier deployment
also needs the project's `text_to_bpmn` extra for that provider interface.
`EFLINT_ADVICE_MAX_INPUT_CHARS` defaults to 60000; oversized evidence is rejected, not truncated.

## Demo app

`uv run uvicorn agents.eflint_verifier.demo.main:app --port 8310`, then open http://localhost:8310.

- Supply the inputs by pasting, uploading a file, or picking from other agents' storage:
  - the Petri net (PNML or `.pn`): pick a net saved by `petri_net_generator`;
  - the eFLINT norms: pick the self-contained `spec.eflint` of a `text_to_eflint` run;
  - the qualification rules;
  - an optional analysis and scenario.
- Set the operation, bound, timeout and flags, then click **Verify**. *Load sample* fills in a small
  worked example.
- The result shows the verdict, the outcome of each property with its witness trace, the process
  transitions (useful when writing qualification rules), PNML renames, the analysis that was
  submitted, and the raw service result.
- **Stored verification runs** lists `storage/runs/`. Open a run to see its report, and restore its
  inputs into the form to re-run or edit it.
- A badge in the header shows whether the external service (`EFLINT_VERIFIER_URL`) is reachable.
  Browsing works without the service.

## PNML conversion

The service rejected the PNML from `petri_net_generator`. It only accepts a stricter PNML layout,
and our file includes a `finalmarkings` element it doesn't support. Task names like
"Submit request" also break its naming rules. The wrapper therefore converts the PNML before
sending it (`pnml.py`): it adjusts the format, drops the final marking, and renames nodes to slugs
like `submit-request`. It reports the renames, because qualification rules have to use the new
names. The converted file is accepted by the live service.

## Coordinator

- **Trigger:** the `verify_eflint` intent, for verify/check/comply wording plus
  eFLINT/norm/regulation, or an attached eFLINT block. It picks up a search bound from phrases like
  "bound 12" or "within 12 steps". "Verify the model" also goes to the verifier when the project
  already has an eFLINT spec.
- **How users supply inputs:** they paste them as fenced code blocks (```` ```eflint ````,
  ```` ```qualification ````, ```` ```analysis ````, ```` ```pnml ````/```` ```pn ````). These are
  split off before classification and saved with the project, so "verify again" needs no
  re-upload.
- **No Petri net:** if the project has a BPMN model but no Petri net, the coordinator generates one
  with the Petri net generator first.
- **Missing inputs:** it asks for what's missing and lists the process transition names and eFLINT
  acts/events to use when writing the rules.
- **Project state:** a pass or fail on a project in `MODEL_READY_FOR_VERIFICATION` moves it to
  `VERIFIED` or `VERIFICATION_FAILED`. In any other state the check is only recorded in the
  history. A new BPMN model discards the stored Petri net so it isn't reused out of date.

## Tests

Offline tests use a fake of the service's job API, plus opt-in real-engine checks. Run them with the
project environment (`uv run pytest`, or `.venv/bin/python -m pytest`), not a system `pytest`. A
system Python lacks pydantic/httpx; the tests then skip with that reason, and with
`EFLINT_VERIFIER_LIVE=1` pytest stops with an error.

```sh
uv run pytest tests/eflint_verifier tests/test_coordinator_eflint.py    # offline
EFLINT_VERIFIER_LIVE=1 uv run pytest tests/eflint_verifier -v           # + live tests (service on :8100)
EFLINT_VERIFIER_LIVE=1 EFLINT_VERIFIER_KEEP_RUNS=1 uv run pytest tests/eflint_verifier/test_live_service.py -s
EFLINT_COUNTEREXAMPLES_WORKER=/absolute/path/to/eflint-webservice uv run pytest tests/eflint_verifier/test_counterexample_replay.py
uv run pytest tests/test_counterexample_advice.py tests/coordinator/test_counterexamples_ui.py
```

The browser check uses an installed Chrome/Chromium with local fixtures and mocked advice.

Tests write their run records to pytest's temporary directory, so normally nothing appears in
`storage/runs/`. With `EFLINT_VERIFIER_KEEP_RUNS=1` the live tests write to the agent's storage
(or `EFLINT_VERIFIER_RUNS_DIR`), and `-s` prints each run's folder.

## Limitations / next steps

Qualification rules are always required, and the coordinator doesn't create them. A spec generated
by `text_to_eflint` from a project becomes that project's spec, but the rules still have to be
pasted. A natural next step would be an LLM step that drafts the rules and checks them with the
service's `validate` operation.
