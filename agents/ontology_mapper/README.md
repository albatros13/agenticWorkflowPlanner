# ontology_mapper — terms in a text → standard ontology (stub)

**Not implemented yet.** This agent will locate terms in a text and map them to concepts of a standard
ontology, in any domain. For now it defines the interface and checks requests; every valid request
fails with `error_code: "unavailable"`.

- **Intent:** `map_terms`. It is not routed from the coordinator's chat: other agents call it.
- **Used by:** [`text_to_bpmn`](../text_to_bpmn/README.md#mapping-terms-to-an-ontology), if its option
  `map_terms` is on.
- **Service:** `uv run uvicorn agents.ontology_mapper.service:app --port 8600` (`ONTOLOGY_MAPPER_PORT`).

## Interface

Defined in [`schemas.py`](schemas.py).

**Request:** `text`; optionally `ontology`, the one to map to.

**Response:** `mappings`, a list of:

| Field | Meaning |
| --- | --- |
| `surface_form` | the term, exactly as written in the text |
| `start` | where it first occurs (offset), if known |
| `normalized_label`, `ontology`, `concept_id` | the concept, if there is one |
| `match_type` | `exact`, `synonym`, `partial` or `none` |
| `confidence` | from 0 to 1 |

## To implement it

Fill in `OntologyMapperHandler._map` in [`agent.py`](agent.py). Callers need no change. To decide:
which ontologies, how to find terms, and how to look concepts up (concept ids should not come from an
LLM's memory).
