# Running

Secrets (`ANTHROPIC_API_KEY` / `OPENAI_API_KEY`, `QDRANT_URL` / `QDRANT_API_KEY`, …) are read from
the repo-root `.env` (see `.env-example`). Explanations, APIs and settings: [`README.md`](README.md)
and each agent's `agents/<agent>/README.md`.

## Environments

```bash
uv sync --extra all --extra dev      # whole stack, one env, from the repo root
uv sync --extra <agent>              # one agent's deps in the shared env
cd agents/<agent> && uv sync         # one agent in its own isolated env (then run the commands below from there)
```

Agent extras: `text_to_bpmn`, `text_to_eflint`, `coordinator`, `regulatory_docs`,
`petri_net_generator`, `petriflow_generator`, `ontology_mapper`, `eflint_verifier`.

## Agents and demos

```bash
uv run uvicorn agents.coordinator.service:app            --port 8070   # coordinator: chat at /, workbench at /workbench (one worker only)
uv run uvicorn agents.text_to_bpmn.service:app           --port 8120   # text -> BPMN service
uv run uvicorn agents.regulatory_docs.service:app        --port 8111   # regulatory docs service
uv run uvicorn agents.text_to_eflint.service:app         --port 8091   # text -> eFLINT service
uv run uvicorn agents.petri_net_generator.service:app    --port 8200   # text / BPMN -> Petri net service
uv run uvicorn agents.petriflow_generator.service:app    --port 8220   # BPMN -> Petriflow service
uv run uvicorn agents.eflint_verifier.service:app        --port 8300   # eFLINT verifier service (needs external service)
uv run uvicorn agents.qualification_proposer.service:app --port 8400   # qualification proposer service
uv run uvicorn agents.eflint_property_author.service:app --port 8500   # eFLINT property author service
uv run uvicorn agents.ontology_mapper.service:app        --port 8600   # ontology mapping service (stub)
uv run python -m agents.petri_net_generator.from_bpmn_run                   # list saved text_to_bpmn runs
uv run python -m agents.petri_net_generator.from_bpmn_run <run_id> --out nets/ --dot
uv run python -m agents.petriflow_generator.from_bpmn_run <run_id> --out models/

uv run uvicorn agents.regulatory_docs.demo.main:app      --port 8110   # regulatory docs demo
uv run uvicorn agents.text_to_bpmn.demo.main:app         --port 8080   # text -> BPMN demo
uv run uvicorn agents.petri_net_generator.demo.main:app  --port 8210   # Petri net viewer (token game)
uv run uvicorn agents.petriflow_generator.demo.main:app  --port 8230   # Petriflow demo (needs internet: libraries from a CDN)
uv run uvicorn agents.text_to_eflint.demo.main:app       --port 8090   # text -> eFLINT demo
uv run uvicorn agents.eflint_verifier.demo.main:app      --port 8310   # eFLINT verifier demo
```

The services' REST API is described in [REST-API-REVIEW-FIX.md](docs/review/REST-API-REVIEW-FIX.md).
Started with `python -m agents.<agent>.service`, they listen on this machine only; `AGENT_HOST` and
`AGENT_API_TOKEN` open them to others.

## External eFLINT model-checking service

Needed by the eFLINT verifier, qualification proposer and property author
(default `http://127.0.0.1:8100`, override with `EFLINT_VERIFIER_URL`):

```bash
cd <path-to>/eflint-model-checking
cargo run -p eflint-webservice
# or, for the live engine tests:
CMAKE_POLICY_VERSION_MINIMUM=3.5 cargo build -p eflint-webservice -p clingo-runtime --features clingo/static-linking
target/debug/eflint-webservice --bind 127.0.0.1:8100
```

## Tests

Use the project env (`uv run pytest`), not a system `pytest`. For a fully offline run, blank the
`.env` keys and leave `*_LIVE` unset (see [README § Testing](README.md#testing)).

```bash
uv run pytest -q                                                                  # whole offline suite
uv run pytest -q tests/text_to_eflint
uv run pytest -q tests/petri_net_generator tests/test_coordinator_petri_net.py
uv run pytest -q tests/petriflow_generator
uv run pytest -q tests/eflint_verifier tests/test_coordinator_eflint.py
uv run pytest -q tests/coordinator/test_workbench.py tests/coordinator/test_workbench_ui.py   # UI test needs Chrome/Chromium

# live, against the external service on :8100
EFLINT_VERIFIER_LIVE=1 EFLINT_PROPERTIES_LIVE=1 QUALIFICATION_LIVE=1 uv run pytest -q -rs \
  tests/eflint_verifier tests/eflint_property_author tests/qualification_proposer
EFLINT_COUNTEREXAMPLES_WORKER=/absolute/path/to/target/debug/eflint-webservice \
  uv run pytest -q tests/eflint_verifier/test_counterexample_replay.py
```
