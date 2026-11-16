# Qualification proposer

Proposes qualification rules for a project's Petri net and eFLINT specification.
The proposer runs inside the coordinator. No extra server is needed.

Select a project with a stored Petri net and specification, then use:

```text
Propose qualification rules.
Show qualification proposal <id>.
Repair qualification proposal <id>: <answer a question or explain a correction>
Validate qualification proposal <id>.
Accept qualification proposal <id>.
```

Append regulatory text in a fenced `regulation` block to the propose command when
available. The project description is included automatically. Equivalent natural
language proposal requests can also be routed by the classifier; the explicit
commands bypass AI classification. Inspection, validation and acceptance use no AI.

Verification recognizes saved proposals across sessions. If no active rules exist,
it identifies the latest proposal and gives its acceptance command, or explains
whether validation or regeneration is needed. Generated proposals become
verification inputs after `Accept qualification proposal <id>`. This command also
accepts proposals with open questions or unresolved mappings, without another AI
call. Questions and coverage remain recorded in the saved proposal for reference.

Each proposal or explicit repair invokes the configured structured-output provider
once. There are no automatic repair calls. `QUALIFICATION_MAX_OUTPUT_TOKENS` defaults
to 8192; `QUALIFICATION_MAX_INPUT_CHARS` defaults to 20000 and covers instructions,
request and schema. This is a character cap, not an exact provider token quota.
Oversized requests are rejected before generation. Inputs are never silently cut.

The agent accepts Petri-net `ModelInput` and normative eFLINT `ModelInput` bundles
(including dependency maps) through the existing agent contract. Chat currently
loads self-contained eFLINT and PNML or textual `.pn` from the project handoff.
PNML is normalized using the verifier's names and imported through PM4Py. PM4Py
does not import this project's textual `.pn` language: those compact nets are sent
verbatim instead, with extracted transition names. eFLINT is sent intact because
the planner's subset parser cannot inspect every construct in the UWV models.

Rules are rendered from typed structured data, then validated by the Rust service's
`validate`/`run` target. Compilation establishes name/type/syntax compatibility,
not correct normative interpretation or compliance. Uncertain mappings are omitted
and reported as questions. Every transition must be classified as used, intentionally
unmapped, or unresolved. Open questions do not prevent explicit acceptance;
empty rules and invalid compositions still do. Acceptance activates the proposed
rules as written, including when some transitions remain unresolved.

Proposal revisions are immutable under the agent's private runs directory. Override
it with `QUALIFICATION_RUNS_DIR`. Repairs and revalidations create new revisions;
show their returned IDs to inspect them. Repairing the currently active proposal updates the
active rules immediately, without another accept command. Generation diagnostics still run
and are saved, but questions or invalid composition do not prevent that update. Empty or
unrenderable revisions leave active rules unchanged. Edits of drafts or older proposals stay
drafts until explicit acceptance. Acceptance revalidates, checks model/context fingerprints,
preserves previous rules in project adoption history, and invalidates verification.
Direct edits of active rules also preserve history and invalidate verification.
Changed models or context block stale proposals and accepted-rule reuse. Explicit
manual qualification blocks retain their existing workflow.

Default tests: `python -m pytest tests/qualification_proposer`.
Optional local Rust/UWV checks: `QUALIFICATION_LIVE=1 python -m pytest tests/qualification_proposer`.
Neither uses Claude. Scenario evaluation, per-rule acceptance, and a dedicated
review UI are deferred. No changes to the Rust service are required.

For the full UWV reference case, the response includes 11 rules and coverage of
40 transitions, not just the plain `.qr` text. A representative structured response
is about 14,344 characters before wire encoding. A local heuristic suggests roughly
4,000–6,000 output tokens; this is an estimate, not a measured Claude generation.
The 8,192-token default provides room for explanations and questions. It is a
maximum, not a target response length. If the error says `output was truncated`,
increase `QUALIFICATION_MAX_OUTPUT_TOKENS` and restart the coordinator. Provider
rate/quota errors are separate and cannot be fixed by raising this setting.
