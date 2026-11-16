# eFLINT generation comparison

A standalone Python project for comparing:

- **JSON first:** the model generates structured declaration fields; Python renders eFLINT.
- **Direct:** the model generates raw eFLINT source.

Both artifacts are parsed and evaluated by the same checker against the same independently
specified behaviour tests. This project has its own package, CLI, data and tests. It can be
copied into its own repository; it does not import the parent application or read its settings.

## Install and run offline

From this directory:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest -q
eflint-compare list
eflint-compare demo --out results/smoke
```

`python -m eflint_compare` also works in place of `eflint-compare`.

The demo uses known-good fixtures and makes **no API calls**. It checks the experiment's
plumbing; its pass rates say nothing about model quality. Choose a new output directory for
each run: existing results are never overwritten.

## Run a live comparison

Set `OPENAI_API_KEY` or `ANTHROPIC_API_KEY` in the environment and supply an explicit model ID.
The CLI does not load `.env` files. For example, after setting `MODEL` to the desired ID:

```bash
eflint-compare run \
  --provider openai --model "$MODEL" \
  --repeats 5 --max-repairs 2 \
  --out results/openai-tool
```

For Anthropic, use `--provider anthropic` and a model supporting forced tool use. Live runs
send the selected policies and vocabulary to the chosen API. With four cases, five repeats
and two repair rounds, a run makes between 40 and 120 requests, excluding failed requests
that terminate a case early. There are no hidden transport retries.

Useful variants:

```bash
# No repairs: compare initial output quality alone.
eflint-compare run --provider openai --model "$MODEL" \
  --repeats 5 --max-repairs 0 --out results/first-attempt

# Plain text generation for both formats: remove the JSON tool constraint.
eflint-compare run --provider openai --model "$MODEL" \
  --json-mode text --repeats 5 --out results/text-only

# Focus on one case.
eflint-compare run --provider anthropic --model "$MODEL" \
  --cases consent --repeats 5 --out results/consent
```

`--max-tokens` defaults to 4096 per call; `--timeout` defaults to 120 seconds. Both methods
use the same settings. `--temperature` is omitted unless supplied, because support varies
by model. `--base-url` accepts a compatible API base URL, including `/v1`. The OpenAI adapter
uses Chat Completions with `max_completion_tokens`; compatibility depends on the endpoint.

In default `--json-mode tool`, OpenAI uses a forced function call with strict JSON Schema;
Anthropic uses a forced tool call with an input schema, followed by local validation. Direct
generation uses ordinary text output. This measures the practical format-plus-provider
configuration. Use `--json-mode text` to compare prompted output formats without forced tools.
API parameter references: [OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)
and [Anthropic Messages](https://platform.claude.com/docs/en/api/typescript/messages/create).

## Experimental controls

The model, policy, vocabulary contract, supported language, token limit and repair budget are
shared. Both methods receive the same modelling instructions, with only output-format
instructions and schema delivery varying. Neither receives a solved example or reference answer.
The shared vocabulary fixes declaration names, types, domains and argument order, while leaving
rule conditions and effects for the model to infer. Initial state is supplied by the harness.

Both methods generate **declarations only**. Citation extraction, quotations, initial-state
generation and model-authored scenarios are excluded from both arms. The JSON representation
uses the production generator's declaration fields, but this is a controlled experiment,
not a bit-for-bit execution of the production agent and its prompts.

Each case has two development scenarios and separate held-out scenarios:

1. Generate JSON or direct eFLINT.
2. For JSON, validate its schema and deterministically render eFLINT.
3. Parse the actual eFLINT artifact, check its declaration signatures and types, and run the
   development scenarios.
4. If development checks fail, return their errors to the model within the repair budget.
5. Score the candidate on held-out scenarios. Those findings never enter a prompt, determine
   early stopping, or select a candidate.

The retained candidate is ranked by development success, static validity, syntax validity,
format validity, then fewer development errors. Ties retain the earlier candidate. A case
stops once its development checks pass, even if held-out checks fail. Every scenario starts
from an independent copy of the case's initial state.

Pairs are run sequentially with shuffled case order and shuffled method order within each
pair. `--order-seed` reproduces this schedule; it does **not** seed the model. Provider caching
and sampling can still affect latency and results. Use repeated runs and inspect individual
cases before drawing conclusions.

## Included cases

These are synthetic policies authored for the experiment, not claims about actual legislation.

| Case | Behaviour | Development scenarios | Held-out scenarios |
| --- | --- | ---: | ---: |
| `consent` | Consent, withdrawal, person/purpose scope, renewal | 2 | 4 |
| `response-duty` | Duty creation, deadline violation, fulfilment, request isolation | 2 | 4 |
| `access-exception` | Training or escort, suspension precedence, area/person scope | 2 | 5 |
| `expense-boundary` | Receipt requirement, inclusive upper limit, zero, finite role domains | 2 | 5 |

Reference declarations live in `src/eflint_compare/data/references/`. They are used only by
the offline demo and regression tests. API requests never include them.

## Results and metrics

Each run produces:

```text
report.json                         configuration, provenance, schedule, all metrics
summary.md                          aggregate table and paired outcomes
runs.csv                            one row per case, repeat and method
cases.json                          exact dataset snapshot, including held-out tests
schema.json                         structured-output schema
<case>/repeat-<n>/<method>/
  result.json                       metrics and attempt history
  selected.eflint                    retained candidate, if available
  attempt-<n>/
    request.json                    exact system/user text and generation settings
    response.txt                    model output, if an API response was received
    spec.eflint                     direct or rendered artifact, if available
    attempt.json                    validation, usage, latency, provider model/request ID
```

Reports are updated after each completed case/method run. Interrupted runs retain completed
results and `completed: false`; rerun into a new directory. Credentials and request headers
are not written to artifacts.

- **First/final pass:** fraction of runs passing all development and held-out scenarios before
  and after repair. Syntax or provider failures count as failures.
- **Syntax validity:** fraction whose emitted eFLINT parses. Static validity is recorded separately.
- **Held-out scenario pass rate:** passed held-out scenarios divided by all scheduled held-out
  scenarios, including those that could not execute because generation failed.
- **Repairs:** number of additional API calls after the first attempt.
- **Tokens:** all attempts, including discarded repairs. Unknown usage is `null`, not zero.
  Anthropic input totals include ordinary, cache-read and cache-creation tokens; raw usage is
  preserved. OpenAI prompt tokens already include cached tokens.
- **Latency:** summed wall time around API calls, including failed calls. Total run elapsed
  time is also recorded. This is not pure model inference time.
- **Paired outcomes:** both pass, JSON only, direct only, or neither, for each case/repeat pair.

Token counts are reported without a dollar estimate: pricing and cache discounts depend on
the chosen model and provider. Failed HTTP calls have unknown usage. API failures are counted
separately and produce CLI exit code 2. A completed live benchmark returns 0 even when models
fail policy tests; the failing model results are the measurement. A failing fixture demo returns 1.

## Add policies

Copy an existing case JSON file into your own directory, change its ID, policy text, vocabulary,
declaration signatures, initial state and scenarios, then run:

```bash
eflint-compare run --provider openai --model "$MODEL" \
  --cases-dir ./my-cases --repeats 5 --out results/my-cases
```

Each case requires at least one development scenario and one held-out scenario, with unique
names. Steps use `assert`, `retract`, `perform` or `query`; queries use `holds`, `enabled` or
`violated` and an explicit Boolean `expect` (default true). Terms are eFLINT strings. A
`perform` with `expect: false` checks that an act is disabled without performing it.

The optional `required_signatures` mapping contains declaration structure only; conditions
and effects are rejected there. Both methods see this mapping. Held-out scenarios and initial
state are absent from generation prompts; development feedback may reveal development state
and expectations after a failure. Verify custom scenarios against a trusted reference before
spending API calls. The offline demo supports the bundled reference fixtures only.

## Scope and checker provenance

The checker is a frozen copy of six modules from the parent project's
`agents/text_to_eflint/generation/`; source commit and SHA-256 hashes are recorded in
`src/eflint_compare/_vendor/PROVENANCE.json`. It is bundled to keep this experiment independent
of changes to the application. No upstream reference policy files or third-party policy
datasets were copied into the project.

This checker implements a **subset** of eFLINT and is not the official interpreter. Both arms
are restricted to the common representable subset; this experiment does not measure the
expressiveness advantage of unrestricted direct eFLINT. Unsupported constructs include
`Conditioned by` in the internal representation, `Event`, `Extend`, arithmetic and signed
integer literals in the parser. The expense case tests zero and positive integer boundaries.

Passing these tests demonstrates behaviour on the included scenarios under this simulator,
not complete semantic equivalence, legal correctness, or compatibility with the official
interpreter. Expanding the dataset and adding official-interpreter validation are useful next
steps before using benchmark results to change the production architecture.
