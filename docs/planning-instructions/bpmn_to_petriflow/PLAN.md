# BPMN → Petriflow: feasibility and plan

*10 December 2026. No code was changed. The experiments ran outside the repository.*

## Summary

| Question | Answer |
| --- | --- |
| Can we generate Petriflow? | **Yes.** A throwaway converter turned all three stored BPMN models into XML that is valid against the official schema. |
| Can we show it? | **Yes, in our own demo.** Official Apache-2.0 JavaScript libraries drew a converted model and ran its token game in Chrome. |
| From BPMN or from text? | **From BPMN, plus the run's stored IR.** Not directly from text. See [section 1](#1-from-bpmn-or-directly-from-text). |
| Main difficulty | Not the XML but what BPMN does not say: who decides at a gateway, which data a task needs, and what is automatic. |
| Effort | Roughly 6–8 days for a validated, viewable model; 5–7 more for an executable one. |

**Not tested:** deploying to the Petriflow engine (NAE), and compiling the generated Groovy actions.

## 1. From BPMN or directly from text?

**From BPMN, with the IR filling in what BPMN drops.** The LLM reads the text once, as it does now,
and code derives everything else:

```
text ──LLM──> evidence + IR ──code──> BPMN (reviewed, edited, compared) ──code──> Petriflow
                         └── roles, thresholds, timing, data, evidence ─────────────┘
                         BPMN ──code──> PNML ──> eFLINT verification   (as today)
```

| | From text | From BPMN only | **From BPMN + IR** |
| --- | --- | --- | --- |
| Agrees with the BPMN the user reviewed | No: a second, independent interpretation | Yes | **Yes** |
| Follows chat edits, undo and versions | No | Yes | **Yes** (a version stores both) |
| Repeatable, no LLM cost | No | Yes | **Yes** |
| Agrees with the net that eFLINT verifies | Not necessarily | Same source | **Same source** |
| Works on BPMN from elsewhere | – | Yes | **Yes**, with less detail |
| Timing, thresholds, data objects, evidence | If the LLM finds them | Lost | **Kept** |
| Forms and data fields | Best | Poor | Fair; see phase 5 |

What our BPMN leaves out, although the IR has it: temporal constraints ("after 3 months"),
data objects, the exception flag, evidence references, and thresholds (which go to the DMN).
All three stored models have timing constraints that reach the BPMN only as words in a task name, if at all.

**The argument for text** is real but narrow: Petriflow is data-centric, and forms, fields and
separate case types come from the text rather than from a control-flow diagram. That is better
solved by a later step in which the LLM *proposes fields for existing tasks* and the user approves
them (phase 5). It must not redesign the flow.

Outside evidence, none of it decisive:

- Petriflow's authors describe transforming BPMN, and report that AI tools given their rules
  produced functional models "with some degree of errors" [1]. That was also from BPMN.
- A 2026 benchmark of 17 LLMs names *valid* model output as a weak point of text → BPMN XML [2].
- I found no study that compares the two routes for Petriflow.

## 2. Feasibility of generation

### What maps to what

The official report [1] defines the rules. Ours follow it, except where noted.

| BPMN / IR | Petriflow | Difficulty |
| --- | --- | --- |
| Task | Transition with an input place | Easy |
| Sequence flow, XOR merge | Arc into the next task's shared input place | Easy |
| Start / end event | Automatic transition; start place holds 1 token | Easy |
| Lane | `role`, and `roleRef` with `perform` on each task | Easy; but see "Unassigned" |
| AND split / join | One transition with several output / input places | Easy |
| XOR split | Choice field on a form, plus output arcs whose weight is 0 or 1 | Medium: an action sets the weights |
| XOR with thresholds (DMN) | Number fields, and an action that evaluates the rule | Medium |
| OR split and join | As XOR with multiple choice; the join's input arcs use the **same** weights | Hard: only for a split with a matching join |
| Sub-process | Plain task (ours are always empty boxes) | Easy; a separate process later |
| Temporal constraint | `time` trigger for "after"; a note otherwise | Medium: BPMN lacks it, so needs the IR |
| Data object | Data field; type unknown | Hard without user input |

### What the experiment showed

| Model | Petriflow | XSD | Can it run to the end? |
| --- | --- | --- | --- |
| `3ccd604e667f` BPH Management | 16 transitions, 18 places, 34 arcs | valid | Yes |
| `b707a4eb3a49` BPH Medical Treatment | 16 transitions, 18 places, 34 arcs | valid | Yes |
| `81b43688ed8a` FRAME AI Agent | 26 transitions, 31 places, 59 arcs | valid | **No: deadlock** |

Each state space was explored completely. No stored model has a loop or an OR gateway, so loops are
untested; OR was tried on a small invented example.

**The deadlock is a mistake in the BPMN model, not in the conversion.** In the FRAME model the AND
gateway "Scenario Selection" waits for both "data complete" *and* "information gap resolved", which
are alternatives, so it never opens. An XOR merge is missing before it. A task without incoming flow
("Capture Functional & Non-Functional Properties") is a second problem. Our existing connectivity
check reports that second one, but not the deadlock, so **a soundness check must be part of the
converter.**

### Could we use Netgrif's own converter?

The Application Builder imports `.bpmn` through a web service (`bpmn2pn.netgrif.cloud`). I tried it on
invented examples only. **Not recommended:**

- OR gateways are converted **wrongly without any error**: one branch can never run.
- XOR labels and conditions are dropped; branches become competing tasks named `t0`, `t1`.
- The output fails the official schema (required elements are missing), although the Builder reads it.
- "Unassigned" becomes a role.
- It **uploads the model to a third party**. I found no published source to run it ourselves.

## 3. Feasibility of visualization

![A stored BPH model as Petriflow, drawn with the official library](petriflow_rendering.png)

*`3ccd604e667f`, drawn by `@netgrif/petri.svg`. Positions come from the BPMN layout.*

| Option | Result | Verdict |
| --- | --- | --- |
| **`@netgrif/petriflow` + `@netgrif/petri.svg`** in our demo | Parsed, drawn and simulated, no framework needed | **Recommended** |
| Application Builder, opening a downloaded file | Works; full editor | **Recommended as "Download, then open in Builder"** |
| Application Builder by link (`?modelUrl=`) | Works for public URLs; Chrome **blocked** our local server | Only with a self-hosted Builder |
| `@netgrif/petriflow.svg` | Needs Angular 13 | No |
| Our Graphviz / PM4Py viewer | Cannot show roles, or run variable arcs | Keep for PNML only |
| Running application (forms, task lists) | Needs the engine: Java, MongoDB, Elasticsearch, Redis | Phase 4, optional |

Points to handle in the viewer:

- `petri.svg` draws shapes only: no roles, forms, zoom or pan. We add a click-for-details panel and
  the `svg-pan-zoom` we already use.
- It needs a few CSS rules of ours, or every place appears to hold nine tokens.
- Labels overlap on wide models; a net has about twice as many nodes as its BPMN.
- The simulator ignores roles and actions, so the demo must ask which branch to take.

## 4. Risks and how to treat them

| Risk | Treatment |
| --- | --- |
| **Unassigned tasks can be performed by nobody** (or, with the defaults, by everybody, even anonymously). In the stored models the decisions are unassigned. | Built-in roles off; a visible "Staff" role for unassigned tasks, with a warning |
| Choice weights are set too late | Set them in the `finish` / `pre` phase: tokens move right after it |
| Invalid ids: Petriflow wants Java identifiers | One id function, with reserved words and collisions covered |
| Labels injected into Groovy code | Generate code from ids and numbers only, never from text |
| Conditions are prose ("treatment ineffective") | Never guess: make it a human choice unless DMN gives a threshold |
| Format changes | Pin library versions and bundle the XSD, as for BPMN |
| A Petriflow model is taken for verified | eFLINT checks the PNML net. State that in the UI; keep shared ids |

**Licences** (please have these checked before relying on them):

- Language, schema, `petriflow.js`, `petri.svg`: Apache-2.0. The recommended route uses only these.
- Engine: NETGRIF Community License 2.0 (October 2026). **Non-production use only**; research, teaching and
  demos are allowed, real use needs a commercial licence.
- Builder repository: NETGRIF Community License 1.0, which restricts offering it as a service.

## 5. Plan

> **Status, 2026-12-10:** phases 1 and 2 are built, in [`agents/petriflow_generator/`](../../../agents/petriflow_generator/README.md);
> the recommended answers in section 6 were used. Phases 3–5 wait for the decision point.

**A new agent, `agents/petriflow_generator/`**, intent `generate_petriflow`. The existing Petri-net
generator stays as it is: its PM4Py nets cannot hold roles, data or variable arcs, and PM4Py's
AGPL licence is then not involved.

| Phase | Content | Done when | Days |
| --- | --- | --- | --- |
| **1. Compiler** | BPMN → Petriflow, `lxml` only: control flow, lanes → roles, XOR as form choice. Unsupported elements are errors, never dropped. | Stored models validate against the bundled XSD; same input, same output | 3–4 |
| **2. Validation and viewer** | Soundness check that says *which* gateway blocks. Demo: pick a stored run, draw, play, click for role/form, download. | Deadlock in the FRAME model is reported; checked in Chrome | 3–4 |
| *Decision point* | *Is viewing enough, or should it be executable?* | | |
| **3. IR detail** | DMN thresholds as fields and actions, timers, OR split/join, evidence as notes | BPH "IPSS ≥ 25 %" routes by entered value | 3–4 |
| **4. Engine test** | NAE locally in Docker; deploy and walk through both BPH models; Netgrif's own validator for actions | A case runs start to end as each role | 2–3 |
| **5. Forms (optional)** | LLM proposes data fields per task; the user accepts or rejects | Not estimated | – |

Estimates are rough. Phases 1–2 already give a useful result; 3–4 depend on the decision point.

**Recommended first, and independent of Petriflow (about ½ day):** add the soundness check to the BPMN demo.
It finds errors like the FRAME deadlock before any conversion.

**Tests**, offline: one per mapping rule; schema validity; every BPMN task appears exactly once;
soundness verdicts on small good and broken models; token-game traces equal to the PNML net's where
both exist; hostile labels and ids.

## 6. Decisions needed

1. **Viewable or executable?** Recommended: viewable first (phases 1–2), then decide.
2. **Who decides at a gateway?** Recommended: the lane of the preceding task, if the gateway has none.
3. **Unassigned tasks:** a "Staff" role with a warning (recommended), or refuse to convert?

## Sources

1. Juhás et al., *Translation of subset of BPMN to a low-code language based on object-centric
   processes*, interim report v0.1, May 2026. [PDF](https://petriflow.org/_media/reports/Translation_of_subset_of_BPMN.pdf)
2. Lauer et al., *Assessing the Business Process Modeling Competences of Large Language Models*, 2026.
   [arXiv 2601.21787](https://arxiv.org/abs/2601.21787) (from a search summary; not read in full)
3. Inspected repositories: [petriflow](https://github.com/petriflow/petriflow) (`0bb1fd1`),
   [petriflow.js](https://github.com/petriflow/petriflow.js) (npm 2.2.5),
   [petriflow.svg](https://github.com/petriflow/petriflow.svg) (npm `petri.svg` 1.1.1),
   [petriflow.ai](https://github.com/petriflow/petriflow.ai) (`73787e1`: validator, language overview),
   [application-builder](https://github.com/netgrif/application-builder) (`f1bf71b`),
   [application-engine](https://github.com/netgrif/application-engine) (licence only)
