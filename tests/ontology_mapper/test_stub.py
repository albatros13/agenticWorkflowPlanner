"""The ontology mapping agent is a stub: the interface is there, the mapping is not."""
import pytest
from fastapi.testclient import TestClient

from agents.contract import AgentRequest
from agents.ontology_mapper.agent import MAP_TERMS, NOT_IMPLEMENTED, OntologyMapperHandler
from agents.ontology_mapper.service import app


def call(payload, intent=MAP_TERMS):
    return OntologyMapperHandler().handle(AgentRequest(intent=intent, payload=payload))


def test_a_valid_request_is_refused_as_unavailable():
    result = call({"text": "The PSA is measured.", "ontology": "LOINC"})
    assert not result.ok and result.error_code == "unavailable" and result.error == NOT_IMPLEMENTED
    assert result.output == {}  # not an empty list of mappings, which would mean that there are no terms


@pytest.mark.parametrize("payload", [{}, {"text": ""}, {"text": 5}])
def test_an_invalid_request_is_refused_as_invalid(payload):
    assert call(payload).error_code == "invalid"


def test_another_intent_is_refused():
    assert "Unsupported intent" in call({"text": "x"}, intent="something_else").error


def test_service_describes_the_agent():
    manifest = TestClient(app).get("/agent/manifest").json()
    assert manifest["name"] == "ontology_mapper" and manifest["capabilities"][0]["intent"] == MAP_TERMS
