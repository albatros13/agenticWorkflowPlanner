# Example: prostate cancer care (SAS)

A care process for benign prostatic hyperplasia (BPH) and prostate cancer, and the BPMN, Petri net
and Petriflow models that this project's agents made. You can open each model in a demo app.

The models describe **three different processes**, so they cannot be compared with each other:

| Process | Models | Made from |
| --- | --- | --- |
| *BPH and Prostate Cancer Care Pathway*: the care of a patient, from the first visit to treatment and follow-up | BPMN | `sas-prostate-cancer-process.pdf` |
| *FRAME AI Agent for ICP-Adherence in Prostate Cancer / BPH*: an AI agent that supports clinicians in following the care process | BPMN, Petri net | `sas-prostate-cancer-care.pdf` |
| *BPH Medical Treatment*: choosing a medicine, follow-up, and continuing or stopping | Petriflow | a short text that matches points 4–6 of the quality standards in `sas-prostate-cancer-process.pdf` |

## Files

| File | Contents |
| --- | --- |
| **Care pathway** | |
| `sas-prostate-cancer-process.pdf` | description of the care process (5 pages) |
| `sas-prostate-cancer-process.bpmn` | BPMN model: 58 elements, two lanes (family physician, urologist) |
| `svg/sas-prostate-cancer-process-bpmn.svg` | drawing of the BPMN model |
| **AI agent** | |
| `sas-prostate-cancer-care.pdf` | description of the FRAME pilot use case (7 pages) |
| `sas-prostate-cancer-care.bpmn` | BPMN model |
| `sas-prostate-cancer-care.pnml` | Petri net (PNML), made from the BPMN model |
| `svg/sas-prosatte-cancer-care-bpmn.svg` | drawing of the BPMN model |
| `svg/sas-prostate-cancer-care-petri-net-left-right.svg`, `svg/…-top-bottom.svg` | drawings of the Petri net in two layouts |
| **Medical treatment** | |
| `sas-prostate-cancer-care.petriflow.xml` | Petriflow model |
| `svg/sas-prostate-cancer-care-petriflow.svg` | drawing of the Petriflow model, with a legend of the roles |

To just look at a drawing, open a file from `svg/` in a browser.

## How the files were produced

1. **Text → BPMN:** `text_to_bpmn` generated the models from the texts with an Anthropic LLM.
2. **BPMN → Petri net:** `petri_net_generator` converted the BPMN model, without an LLM.
3. **BPMN → Petriflow:** `petriflow_generator` converted the BPMN model of *BPH Medical Treatment*,
   without an LLM.

The files were downloaded from the demo apps. Generating from the same text again can give a
different BPMN model, because of the LLM. Converting the same BPMN model gives the same result.

## Load and inspect the models

Run the commands from the root of the repository, after `uv sync --extra all`. Loading the models
needs no API keys, but the pages need internet access for their drawing libraries.

### BPMN

```bash
uv run uvicorn agents.text_to_bpmn.demo.main:app --port 8080
```

1. Open http://localhost:8080 and click **Upload BPMN** under *Stored diagrams*.
2. Choose `sas-prostate-cancer-process.bpmn` or `sas-prostate-cancer-care.bpmn`. The second one gives a
   warning that it is not well connected (see [Known problems](#known-problems)).
3. Click a decision to see its conditions. **Download .svg** saves the drawing.
4. Optional: **Add to stored diagrams** keeps the model, so that the other demos can try to convert it.

To generate a model from a PDF instead, use **Upload file**, check the text and click **Generate**.
This needs an `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` and sends the text to that provider.

### Petri net

```bash
uv run uvicorn agents.petri_net_generator.demo.main:app --port 8210
```

1. Open http://localhost:8210 and click **Choose .pnml…** under *Open a PNML file*.
2. Choose `sas-prostate-cancer-care.pnml`.
3. Click a green transition to fire it. The tokens, the fired sequence and the marking follow along;
   **Undo** and **Reset** go back.
4. **Top → bottom** changes the layout. *Validation*, under the drawing, lists what is wrong with
   the net.

### Petriflow

```bash
uv run uvicorn agents.petriflow_generator.demo.main:app --port 8230
```

1. Open http://localhost:8230 and click **Choose .xml…** under *Open a Petriflow file*.
2. Choose `sas-prostate-cancer-care.petriflow.xml`.
3. Click a step with a green border to perform it. At a decision, choose the branch. The colour of a
   step shows the role that performs it; grey steps run automatically.

## Known problems

The models show what the agents make without corrections. They are **not** clinical guidance.

### Care pathway (BPMN)

The model is valid BPMN and well connected, but differs from the PDF:

- **Surgery for BPH:** prophylaxis is drawn as an alternative to the three operations, and is followed by
  all three at once. It should always be given, with one operation.
- **Bone scan:** the decision has one way out and no criteria, so it has no effect. The bone scan is part of the
  step before it, for every patient.
- **Follow-up of prostate cancer:** there is no branch for surveillance, brachytherapy or palliative treatment.
- **Additional tests:** when several are done, each leads to the biopsy decision separately. They should
  come together first.
- **Combined medicines for BPH:** only the follow-up after one month is done, not the one after three.
- **Left out:** the two-month limit for starting radiotherapy or surgery, and the operation for prostates of 30–60 g
  with middle-lobe involvement.

It does not convert well either. `petri_net_generator` makes a net that fails the soundness check, because the
number of tokens can grow without end. `petriflow_generator` refuses it, because it does not support inclusive gateways.

### AI agent (BPMN and Petri net)

- Nothing leads to *Capture Functional & Non-Functional Properties*, so the Petri net has two
  sources instead of one.
- *Scenario Selection Gateway* waits for two branches of which only one is ever taken. Unless the
  case is deferred, the process gets stuck there, and the steps after it never run.
- The Petri net is less detailed than the process: five sub-processes are single transitions, marked
  "(sub-process)".

### Medical treatment (Petriflow)

The model has no such errors: every run can reach an end.
