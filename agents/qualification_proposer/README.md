# Qualification proposer

Guides a conversation about qualification rules for a project's Petri net and eFLINT specification.
The proposer runs inside the coordinator. No extra server is needed.

Select a project with a stored Petri net and specification. In the project's **Project models**
panel, use **Add eFLINT** and **Add Petri net** to upload files or paste source.
Alternatively, use **Add BPMN** there, followed by `Generate Petri net` in chat.
Then use:

```text
Propose qualification rules.
<answer the model-specific question in ordinary language>
<answer further questions, or ask for an explanation or correction>
yes, use these rules
```

The first response asks one focused question about the supplied models. Each answer
is remembered, including intentions and constraints in the opening request. The agent
clarifies meanings, actors, conditions and uncertain mappings, rather than questioning
every transition. Ask for explanations, correct an earlier answer, or leave a mapping
out. Deferred mappings stay visibly unresolved and generate no speculative rules.
Once enough decisions are established, chat shows the rules, their meanings, omitted
mappings and composition validation. A partial proposal can be accepted; an empty or
invalid proposal cannot. A plain `yes` answers the current question during questioning;
at the final review, `yes` or `yes, use these rules` activates that displayed proposal.
Approval with a correction instead produces a revision requiring another review.

Use `Pause qualification conversation`, `Resume qualification conversation`,
`Cancel qualification conversation`, or `Start over`. Repeating the proposal request
resumes an unfinished conversation; explicitly starting over creates a fresh one. There
is one unfinished conversation per project. Explicit commands for other tasks pause it.
Ordinary answers reach the conversation before intent classification, even when they
contain words such as “verify” or “process”.

Saved proposals retain their existing commands:

```text
Show qualification proposal <id>.
Repair qualification proposal <id>: <answer a question or explain a correction>
Validate qualification proposal <id>.
Accept qualification proposal <id>.
```

Append regulatory text in a fenced `regulation` block to the propose command when
available. The project description is included automatically. Equivalent natural
language proposal requests can also be routed by the classifier, preserving the entire
opening message. Explicit commands bypass AI classification. Inspection, pause/resume,
cancellation, validation and approval use no AI.

Verification recognizes saved proposals across sessions. If no active rules exist,
it identifies the latest proposal and gives its acceptance command, or explains
whether validation or regeneration is needed. Generated proposals become
verification inputs after `Accept qualification proposal <id>`. This command also
accepts proposals with open questions or unresolved mappings, without another AI
call. Questions and coverage remain recorded in the saved proposal for reference.

Each conversational answer, direct API proposal or explicit repair invokes the configured
structured-output provider once. Question-only turns never call the validator. There are
no automatic repair calls. `QUALIFICATION_MAX_OUTPUT_TOKENS` defaults
to 8192; `QUALIFICATION_MAX_INPUT_CHARS` defaults to 20000 and covers instructions,
request and schema. This is a character cap, not an exact provider token quota.
Oversized requests are rejected before generation, including the full prior transcript.
Inputs and earlier answers are never silently cut. Provider failures leave the previous
conversation revision intact for retry; validation failures preserve the review and draft.

`converse_qualification` accepts `{inputs, message, previous_revision_id?}`; its typed
result has `phase` (`questioning` or `review`), `reply`, one `question` or final `review`,
accumulated `decisions`, `deferred_mappings`, and an optional existing `Draft`. Saved
results also include the revision ID, input fingerprint, full transcript, and optional
`proposal_id` / `proposal`. `show_qualification_conversation` reads a revision using
`{revision_id}` without generation. The original `propose_qualification` agent API still
performs one-call drafting for compatible direct clients.

The existing chat endpoint and `reply`, `needs_input`, `agent_result` fields carry this
flow; no dedicated UI or REST endpoint is needed. The project keeps the conversation
reference in `Project.agent_refs['qualification_proposer']`; projects saved with the older
`qualification_conversation` field are read unchanged. Conversation revisions
are immutable `conversation.json` files under the proposer's private runs directory;
review revisions also contain the existing `proposal.json` and `rules.qr`. Old proposals
remain usable without migration. Project ownership, revision, inputs and current artifacts
are checked before advancement and acceptance. Changed models/context/artifacts require
a fresh conversation. Short filesystem locks protect final compare-and-save operations
across the threads of one coordinator process (run one worker per storage directory);
provider and validator calls run outside these locks.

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
and are saved. Open questions do not prevent that update, but the revision must pass the same
composition validation as acceptance. Empty, unrenderable or invalid revisions leave active rules
unchanged and stay drafts. Edits of drafts or older proposals stay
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

## Standalone service

```sh
uvicorn agents.qualification_proposer.service:app --port 8400
# or, in its own environment:  cd agents/qualification_proposer && uv sync && uv run uvicorn agents.qualification_proposer.service:app --port 8400
```

The service serves the shared agent contract. It validates through the eFLINT verifier configured
in `config/agents.json` (or the file named by `AGENTS_CONFIG`): in-process, or over HTTP when that
entry says `transport: http`. An unavailable verifier fails validation; the agent never falls back
to a local verifier. Point the coordinator at the service with `transport: http` and `base_url`.
