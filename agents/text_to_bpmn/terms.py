"""Optional: have the terms in the source text mapped to a standard ontology, by the ``ontology_mapper`` agent.

The mappings are notes on the text. They never change the model, and a model is made without them if
the mapping fails.
"""
from __future__ import annotations

import logging

from agents.contract import AgentRequest, AgentResult
from agents.contract.base import call_agent
from agents.ontology_mapper.agent import AGENT_NAME, MAP_TERMS, OntologyMapperHandler
from agents.ontology_mapper.schemas import MapTermsResponse

log = logging.getLogger(__name__)

ARTIFACT = "term_mappings"


def configured_mapper(request: AgentRequest) -> AgentResult:
    """The agent as set up in ``config/agents.json``, for use without a coordinator."""
    from agents.contract import AgentRegistry  # noqa: PLC0415
    from agents.paths import AGENTS_CONFIG  # noqa: PLC0415

    registry = AgentRegistry.from_config(AGENTS_CONFIG, handlers={AGENT_NAME: OntologyMapperHandler()})
    return registry.get(AGENT_NAME).invoke(request)


def map_terms(mapper, text: str, *, correlation_id: str | None = None) -> tuple[list[dict], str | None]:
    """``(mappings, error)``. ``error`` says why there are none, if the mapping failed."""
    try:
        result = call_agent(mapper, AgentRequest(intent=MAP_TERMS, payload={"text": text},
                                                 correlation_id=correlation_id))
        if not result.ok:
            return [], result.error or "The ontology mapping agent failed."
        return MapTermsResponse.model_validate(result.output).model_dump(mode="json")["mappings"], None
    except Exception as exc:  # noqa: BLE001 - an optional step must not cost the user the model
        log.exception("term mapping failed")
        return [], f"The ontology mapping agent failed ({type(exc).__name__})."
