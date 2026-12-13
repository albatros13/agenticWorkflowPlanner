# Agentic Workflow Planner

The Agentic Workflow Planner turns process descriptions and regulations into formal models, and
checks one against the other. From a text such as a clinical guideline it makes a BPMN diagram, and
from that a Petri net or a Petriflow model. From a regulation it makes an executable eFLINT
specification. It can then verify whether the process complies with the regulation.

You work with it by chatting with the **coordinator**, which passes each request to the right agent,
or by opening an agent's own demo app.

```
process text ──► BPMN + DMN ──┬──► Petri net ──────────┐
                              └──► Petriflow model     ├──► qualification rules ──► verification
regulation ────► eFLINT specification ─────────────────┘
                              └──► temporal properties ──► bounded checking
```

## Agents

| Agent | What it does |
| --- | --- |
| [**coordinator**](agents/coordinator/README.md) | Recognizes what you ask for, keeps your projects and their state, and calls the other agents. Has a chat, and a workbench to edit and check the models of a project. |
| [**text_to_bpmn**](agents/text_to_bpmn/README.md) | Makes a BPMN 2.0 model, with DMN 1.3 decision tables, from process text. In the demo you can also ask about a model, change it by chat (with undo and versions), upload and compare models. |
| [**petri_net_generator**](agents/petri_net_generator/README.md) | Turns BPMN or text into a workflow Petri net (PNML) and checks its soundness. The demo plays the token game, and uploads and compares nets. |
| [**petriflow_generator**](agents/petriflow_generator/README.md) | Turns BPMN into a Petriflow model for the Netgrif platform: a Petri net with roles and decision forms. Checks it against the official schema and for soundness. The demo plays, uploads and compares models. |
| [**text_to_eflint**](agents/text_to_eflint/README.md) | Turns regulatory text into an executable eFLINT specification, which it checks, tests with scenarios and repairs. |
| [**qualification_proposer**](agents/qualification_proposer/README.md) | Works out with you, in a conversation, the rules that link the steps of a process to the eFLINT specification. |
| [**eflint_property_author**](agents/eflint_property_author/README.md) | Turns requirements in plain language into temporal (LTL) properties of an eFLINT specification, for you to review and check. |
| [**eflint_verifier**](agents/eflint_verifier/README.md) | Verifies a Petri net against an eFLINT specification and shows counterexamples. Uses the external eFLINT model-checking service. |
| [**regulatory_docs**](agents/regulatory_docs/README.md) | Library of regulatory documents, with semantic search through Qdrant. The demo also deletes documents and manages their vectors. |
| [**ontology_mapper**](agents/ontology_mapper/README.md) | *Not implemented yet.* Will map the terms in a text to a standard ontology. |

## Quick start

Requires Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```bash
uv sync --extra all --extra dev
cp .env-example .env                # then fill in the keys you have
uv run uvicorn agents.coordinator.service:app --port 8000
```

Open **http://localhost:8000/** for the chat, or **/workbench** for the workbench. Things to try:

- paste a process description, to get a BPMN model;
- *"Generate Petri net"* or *"Generate Petriflow"*, for the model of the open project;
- *"Generate eFLINT: …"* with the text of a regulation;
- *"Propose qualification rules"*, when the project has a Petri net and an eFLINT specification;
- *"Verify the process against the eFLINT specification"*;
- *"Propose eFLINT properties: …"* with your requirements;
- *"help"*, for everything the agents can do.

Generating models from text needs `ANTHROPIC_API_KEY` or `OPENAI_API_KEY`; cloud document search
needs `QDRANT_URL`, `QDRANT_API_KEY` and `OPENAI_API_KEY`. Checking rules or properties and
verifying need the external eFLINT service.

Each agent also runs on its own:

| Agent | Service port | Demo port |
| --- | --- | --- |
| text_to_bpmn | 8120 | 8080 |
| petri_net_generator | 8200 | 8210 |
| petriflow_generator | 8220 | 8230 |
| text_to_eflint | 8091 | 8090 |
| eflint_verifier | 8300 | 8310 |
| qualification_proposer | 8400 | – |
| eflint_property_author | 8500 | – |
| regulatory_docs | 8111 | 8110 |
| ontology_mapper (stub) | 8600 | – |

[`RUN.md`](RUN.md) has all the commands, including how to install a single agent and start the
eFLINT service.

## Core principles

- **Evidence over memory:** BPMN elements must be anchored in the source text, so that each task or
  decision can be traced back to a line or page.
- **Code builds the models:** the LLM interprets text; code compiles the result to BPMN, Petri nets
  and Petriflow. eFLINT is drafted by the LLM, then parsed, type-checked and tested.
- **Verification first:** generated models are validated automatically, and problems are reported.
- **Code decides what runs:** the LLM only recognizes the intent of a message; Python does the routing.
- **People accept the rules:** new qualification rules and properties are used only after
  someone accepts them.
- **Agents are interchangeable:** all sub-agents follow one contract and run in-process or over HTTP.
  LLM providers can be swapped in the same way, without changing agent code.

## Architecture

```
            chat · workbench
                   │
             COORDINATOR ──── projects and their state
                   │
             agent contract (in-process, or HTTP)
                   │
   ┌───────────────┴────┬──────────────────┐
process models        regulations        compliance
 text_to_bpmn          text_to_eflint     qualification_proposer ─┐
 petri_net_generator   regulatory_docs    eflint_property_author ─┤
 petriflow_generator     └─► Qdrant       eflint_verifier ◄───────┘
                                            └─► external eFLINT service
```

| Folder | Contents |
| --- | --- |
| `agents/<agent>/` | one agent: source, README, demo and private `storage/` |
| `agents/contract/` | the shared agent contract and registry |
| `api/` | all calls to Anthropic, OpenAI and Qdrant |
| `config/` | agents, storage locations, project states, vectorization profiles |
| `storage/` | the models that agents exchange, per project |
| `tests/`, `docs/` | tests; overview, plans and research notes |

- **Adding an agent:** register it in `config/agents.json`; see
  [the coordinator's README](agents/coordinator/README.md#adding-an-agent).
- **Running an agent remotely:** set `"transport": "http"` and its `base_url` in
  `config/agents.json`, then restart the coordinator.
- **Project states:** a project moves from a captured idea through modelling and verification to
  deployment (`config/project-states.json`). The state decides which actions are allowed; changing
  the description or a model can invalidate earlier verification.
- **Settings:** `LLM_PROVIDER` (`auto`, `anthropic` or `openai`), `ANTHROPIC_MODEL` and
  `OPENAI_MODEL` choose the LLM. Other settings are in the agents' READMEs.

## Testing

```bash
uv run pytest -q
```

Most tests need no keys or network. Some use live services:

- a `.env` file with Qdrant keys turns on tests that write to the cloud Qdrant (and clean up after
  themselves). For an offline run, blank `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `QDRANT_URL` and
  `QDRANT_API_KEY`;
- the `*_LIVE` variables turn on tests against the eFLINT service or an LLM. Leave them unset to
  skip these: any value, even `0`, can turn them on.

Browser tests are skipped when Chrome or Chromium is missing; `REQUIRE_BROWSER=1` makes that a failure.

## Limits and next steps

- **Petriflow:** not yet run on a Netgrif engine. A person chooses the branch at each decision; DMN
  rules, timers and inclusive gateways are not supported yet.
- **eFLINT:** generated specifications are tested with a built-in simulator, not with the official
  interpreter.
- **License:** the Petri net generator uses PM4Py, which is AGPL-3.0.
- **Access:** there is no login yet; `user_id` is taken as given.
- **Planned:** finding similar projects, simulation, and running the generated workflows.

Each agent's README has more detail; see also [`docs/OVERVIEW.md`](docs/OVERVIEW.md).
