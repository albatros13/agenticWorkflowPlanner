"""The option to have the terms in the source text mapped to an ontology, by another agent."""
import json

import pytest
from fastapi.testclient import TestClient

import agents.text_to_bpmn.demo.main as api
from agents.contract import AgentRequest, AgentResult
from agents.contract.models import JobStatus
from agents.ontology_mapper.agent import MAP_TERMS, NOT_IMPLEMENTED
from agents.text_to_bpmn.agent import ENGINEER_PROCESS, TextToBpmnHandler
from agents.text_to_bpmn.runs import load_run
from agents.text_to_bpmn.versions import clone

from .._bpmn_fixtures import TEXT, scripted_provider

MAPPING = {"surface_form": "IPSS", "ontology": "X", "concept_id": "1", "match_type": "exact", "confidence": 0.9}


@pytest.fixture(autouse=True)
def runs(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNS_DIR", str(tmp_path))
    return tmp_path


class Mapper:
    def __init__(self, output=None, error=None):
        self.requests, self.output, self.error = [], output, error

    def __call__(self, request):
        self.requests.append(request)
        if isinstance(self.error, Exception):
            raise self.error
        return AgentResult(agent="m", intent=request.intent, output=self.output or {}, error=self.error,
                           status=JobStatus.failed if self.error else JobStatus.succeeded)


def generate(mapper=None, **payload):
    return TextToBpmnHandler(provider=scripted_provider(), term_mapper=mapper).handle(
        AgentRequest(intent=ENGINEER_PROCESS, payload={"text": TEXT, **payload}))


def test_off_by_default(runs):
    mapper = Mapper({"mappings": [MAPPING]})
    result = generate(mapper)
    assert result.ok and mapper.requests == []
    assert result.output["resources"]["term_mappings"] == []
    assert not (runs / result.artifacts_ref / "term_mappings.json").exists()


def test_mappings_are_returned_and_kept_and_do_not_change_the_model():
    mapper = Mapper({"mappings": [MAPPING]})
    result = generate(mapper, map_terms=True)
    [request] = mapper.requests
    assert request.intent == MAP_TERMS and request.payload["text"].strip() == TEXT.strip()
    [found] = result.output["resources"]["term_mappings"]
    assert found.items() >= MAPPING.items()
    ref = result.artifacts_ref
    assert load_run(ref)["resources"] == result.output["resources"]
    assert load_run(clone(ref, 1))["resources"]["term_mappings"] == [found]
    strip = lambda r: r.output["bpmn_xml"]  # noqa: E731
    assert strip(result) == strip(generate())


@pytest.mark.parametrize("mapper", [
    Mapper(error="down"), Mapper(error=RuntimeError("boom")), Mapper({}), Mapper({"mappings": [{"confidence": 7}]})])
def test_the_model_is_made_even_if_the_mapping_fails(mapper):
    result = generate(mapper, map_terms=True)
    assert result.ok and result.output["validation"]["bpmn_valid"]
    assert result.output["term_mapping_error"] and result.output["resources"]["term_mappings"] == []


def test_a_wrong_option_is_refused():
    assert generate(map_terms="yes").error_code == "invalid"


def test_a_change_keeps_the_mappings():
    first = generate(Mapper({"mappings": [MAPPING]}), map_terms=True).output
    provider = scripted_provider()
    provider.register("process_revision", provider._single["logic_interpretation"])
    changed = TextToBpmnHandler(provider=provider).handle(AgentRequest(intent=ENGINEER_PROCESS, payload={
        "current_artifact": first["bpmn_xml"], "run_ids": [first["run_id"]], "change_instructions": "Rename it."}))
    assert changed.ok, changed.error
    assert changed.output["resources"]["term_mappings"] == first["resources"]["term_mappings"]


def test_demo_says_that_the_agent_is_a_stub(monkeypatch):
    monkeypatch.setattr(api, "_select_provider", lambda settings: scripted_provider())
    response = TestClient(api.app).post("/api/generate", json={"text": TEXT, "map_terms": True})
    assert response.status_code == 200 and response.json()["term_mapping_error"] == NOT_IMPLEMENTED


def test_coordinator_connects_the_agents(tmp_path, monkeypatch):
    for key in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("agents.coordinator.factory.load_dotenv", lambda: None)
    from agents.coordinator.factory import build_coordinator
    from agents.coordinator.projects.json_store import JsonProjectStore

    registry = build_coordinator(store=JsonProjectStore(tmp_path / "p")).registry
    mapper = registry.get("text_to_bpmn")._handler.term_mapper
    assert mapper(AgentRequest(intent=MAP_TERMS, payload={"text": "x"})).error == NOT_IMPLEMENTED
    assert MAP_TERMS not in registry.intents()  # chat does not offer what does not work yet


def test_mappings_of_the_former_built_in_list_are_ignored(runs):
    ref = generate().artifacts_ref
    (runs / ref / "terminology.json").write_text(json.dumps({"name": "terminology", "data": [
        {"element_id": "A1", "element_name": "a", "mappings": [{"surface_form": "PSA"}]}]}))
    run = load_run(ref)
    assert run["resources"]["term_mappings"] == [] and run["warnings"] == []
