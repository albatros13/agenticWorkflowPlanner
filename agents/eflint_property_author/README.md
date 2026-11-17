# eFLINT property author

Describe temporal properties of the current standalone eFLINT specification, review the
compiled LTL, then explicitly accept it to run bounded checking. No BPMN, Petri net or
qualification rules are needed. The existing Rust model-checking webservice supports
this mode without changes.

Select a project with a stored specification (or attach a fenced `eflint` block to a
proposal), then use:

```text
Propose eFLINT properties: The flag must always remain set. Use bound 10.
Show eFLINT properties <id>
Revise eFLINT properties <id>: Check only the initialized state; bound 0.
Validate eFLINT properties <id>
Accept eFLINT properties <id>
Check eFLINT properties
```

Natural-language requests such as “Check that the flag always holds in eFLINT” create
a proposal for review. Acceptance validates again and runs the exact reviewed text.
`Check` submits the active property text to the verifier directly. Each explicit revision or
validation creates a new immutable proposal ID. Revising the active set activates the rendered
revision immediately, without another acceptance step or automatic model check, if it passes
the same compilation validation as acceptance. Open questions remain recorded but do not block
this update. Empty, unrenderable or invalid revisions leave the active set unchanged and stay
drafts. Draft and older-proposal revisions remain drafts. Open questions do not block
acceptance; compilation failures, empty proposals and changed specifications do.
A changed specification requires a new proposal and review. Property results do not
advance the process-verification lifecycle.

The review includes original requirements, formulas, interpretations, assumptions,
action restrictions, free fact creation, start inputs and bound. The chat UI provides
the exact LTL inline and **Download .ltl** for proposals and check results. `Show`
retrieves earlier proposals. Failed validation appears at the start of the review
and in an error panel, including when rendering produced no LTL. Compilation failure
means property checking could not start; it is different from a counterexample.
Revalidation and draft revision return a new proposal ID for review and acceptance. Active-set
revisions instead invalidate previous check results; use `Check eFLINT properties` to check them.

Capitalized finite-domain values such as `Manager` in
`Fact manager Identified by Manager.` are string constants in property arguments:
`"Manager"`. Saved drafts that labelled these literals as constructors with no
arguments can be recovered with `Validate eFLINT properties <id>`, without an AI call.

Defaults are all enabled actions, `Open Facts = None`, model-file initialization with
no additional start prefix, and `EFLINT_VERIFIER_MAX_STATES` (30 unless configured).
Zero is a valid bound. Changes to restrictions or initial inputs must be explicitly
requested and are visible in the next review. The bound counts additional transitions.
Checks use finite traces: `Next` is false at the final state; an `Eventually` failure
does not prove impossibility on longer executions. Variables range over enumerable
model domains, whose emptiness can make formulas vacuous. Disabled actions are not
explored simply by listing them. Compilation is not proof of faithful interpretation.

The agent contract exposes `propose_eflint_properties`, `revise_eflint_properties`,
`show_eflint_properties` and `validate_eflint_properties`. Proposal inputs are:

```json
{
  "inputs": {
    "model": {"language": "eflint", "source": "...", "dependencies": {}},
    "requirements": "...",
    "options": {"max_states": 30}
  }
}
```

Other operations take `proposal_id`; revision also takes `feedback` and can supply
updated `inputs.options`. Acceptance and execution are coordinator operations, using
the existing `verify_eflint` handler with the model in `physical` and LTL in `analysis`.
Dependency maps are supported by the agent API; chat currently uses self-contained
specifications. Missing imports are reported by service validation. The renderer uses
plain analysis identifiers; unsupported names are saved with diagnostics for revision.

Each generation/revision makes one structured provider call. There are no automatic
AI repairs. The renderer builds fully parenthesized LTL from typed formulas; it never
executes provider-written source directly. Invalid drafts and service diagnostics are
retained. Oversized input is rejected without truncation.

Configuration:

- `EFLINT_PROPERTIES_RUNS_DIR`: private proposal storage override.
- `EFLINT_PROPERTIES_MAX_INPUT_CHARS`: total prompt/schema cap (default 60000).
- `EFLINT_PROPERTIES_MAX_OUTPUT_TOKENS`: provider output limit (default 8192).
- Existing `EFLINT_VERIFIER_*` settings control the service and its timeouts.

Proposal directories contain `proposal.json` and `properties.ltl`. Project handoff stores
`properties.ltl`, `properties-accepted.json` and `properties-result.json`, separately from
process-compliance `checks.analysis`. Earlier proposals and verifier runs remain available;
results include the proposal ID and model fingerprint. Results for inputs changed during
execution are labelled outdated.

Counterexamples also have a selectable eFLINT sequence diagram and a single `.eflint`
download containing the checked specification followed by its scenario. A concise LLM
explanation loads afterward; it does not suggest changing the specification or property.

Run offline tests with:

```sh
python -m pytest tests/eflint_property_author
```

For real service checks, set `EFLINT_PROPERTIES_LIVE=1`. Alternatively set
`EFLINT_PROPERTIES_WORKER` to an existing absolute `eflint-webservice` binary path to
exercise its worker engine in temporary directories without starting an HTTP server.
The live tests use deterministic provider fixtures and make no AI calls.
