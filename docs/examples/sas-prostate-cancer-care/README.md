# Example: prostate cancer care (SAS)

A care process for benign prostatic hyperplasia (BPH) and prostate cancer, and the BPMN, Petri net
and Petriflow models that this project's agents made. You can open each model in a demo app.

**Not all models describe the whole PDF.** They were made from three different texts:

| Model | Process | Made from |
| --- | --- | --- |
| BPMN, Petri net | *FRAME AI Agent for ICP-Adherence in Prostate Cancer / BPH*: an AI agent that supports clinicians in following the care process | a description of the FRAME pilot use case, not included here |
| Petriflow | *BPH Medical Treatment*: choosing a medicine, follow-up, and continuing or stopping | a short text that matches points 4–6 of the PDF's quality standards |

So the Petriflow model is **not** a translation of the BPMN model in this folder.

## Files

| File | Contents |
| --- | --- |
| `sas-prostate-cancer-care-process.pdf` | description of the care process (5 pages) |
| `sas-prostate-cancer-care.bpmn` | BPMN 2.0 model |
| `sas-prostate-cancer-care.pnml` | Petri net (PNML), made from the BPMN model |
| `sas-prostate-cancer-care.petriflow.xml` | Petriflow model |
| `svg/sas-prosatte-cancer-care-bpmn.svg` | drawing of the BPMN model |
| `svg/sas-prostate-cancer-care-petri-net-left-right.svg`, `svg/…-top-bottom.svg` | drawings of the Petri net in two layouts |
| `svg/sas-prostate-cancer-care-petriflow.svg` | drawing of the Petriflow model, with a legend of the roles |

To just look at a drawing, open a file from `svg/` in a browser.

## How the files were produced

1. **Text → BPMN:** `text_to_bpmn` generated the model from the text with an Anthropic LLM.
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
2. Choose `sas-prostate-cancer-care.bpmn`. The diagram appears, with a warning that it is not well
   connected (see [Known problems](#known-problems)).
3. Click a decision to see its conditions. **Download .svg** saves the drawing.
4. Optional: **Add to stored diagrams** keeps the model, so that the other two demos can convert it.

To generate a model from the PDF instead, use **Upload file**, check the text and click **Generate**.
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

The BPMN model, and so the Petri net, has errors that came out of the generation:

- Nothing leads to *Capture Functional & Non-Functional Properties*, so the Petri net has two
  sources instead of one.
- *Scenario Selection Gateway* waits for two branches of which only one is ever taken. Unless the
  case is deferred, the process gets stuck there, and the steps after it never run.
- The Petri net is less detailed than the process: five sub-processes are single transitions, marked
  "(sub-process)".

The Petriflow model has no such errors: every run can reach an end.
