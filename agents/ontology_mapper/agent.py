"""The ontology mapping agent handler (intent ``map_terms``). A stub: it checks the request, and then
fails with ``unavailable``, so that nobody takes "not implemented" for "no terms found"."""
from __future__ import annotations

from agents.contract import AgentHandler, AgentManifest, AgentRequest, AgentResult, Capability
from agents.contract.models import JobStatus
from agents.contract.operations import Unavailable, run_operation

from .schemas import MapTermsRequest, MapTermsResponse

AGENT_NAME = "ontology_mapper"
MAP_TERMS = "map_terms"
NOT_IMPLEMENTED = "The ontology mapping agent is not implemented yet."


class OntologyMapperHandler(AgentHandler):
    def manifest(self) -> AgentManifest:
        return AgentManifest(
            name=AGENT_NAME,
            version="0.0.1",
            description="Locate terms in a text and map them to a standard ontology. Not implemented yet.",
            capabilities=[Capability(
                intent=MAP_TERMS,
                description="Text -> terms with their ontology concepts. Not implemented yet.",
                input_schema=MapTermsRequest.model_json_schema(),
                output_schema=MapTermsResponse.model_json_schema(),
            )],
        )

    def handle(self, request: AgentRequest) -> AgentResult:
        if request.intent != MAP_TERMS:
            return AgentResult(agent=AGENT_NAME, intent=request.intent, status=JobStatus.failed, error_code="invalid",
                               error=f"Unsupported intent {request.intent!r}; this agent serves {MAP_TERMS!r}.")
        return run_operation(AGENT_NAME, request, lambda payload: self._map(MapTermsRequest.model_validate(payload)))

    def _map(self, request: MapTermsRequest) -> dict:
        # To do: return MapTermsResponse(mappings=[...]).model_dump(mode="json")
        raise Unavailable(NOT_IMPLEMENTED)
