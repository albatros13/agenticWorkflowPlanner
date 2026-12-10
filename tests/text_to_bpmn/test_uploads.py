"""Uploading a BPMN model and storing it (offline)."""
import pytest
from fastapi.testclient import TestClient

import agents.text_to_bpmn.demo.main as demo
from agents.contract import AgentRequest
from agents.text_to_bpmn.agent import ENGINEER_PROCESS, TextToBpmnHandler
from agents.text_to_bpmn.pipeline.validation.schema import check_connectivity
from agents.text_to_bpmn.runs import delete_run
from agents.text_to_bpmn.uploads import check_bpmn

from .._bpmn_fixtures import TEXT, scripted_provider


@pytest.fixture
def provider(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNS_DIR", str(tmp_path / "runs"))
    provider = scripted_provider()
    monkeypatch.setattr(demo, "_select_provider", lambda settings: provider)
    return provider


@pytest.fixture
def client(provider):
    return TestClient(demo.app)


@pytest.fixture
def xml(provider):
    output = TextToBpmnHandler(provider=provider).handle(
        AgentRequest(intent=ENGINEER_PROCESS, payload={"text": TEXT})).output
    delete_run(output["run_id"])
    return output["bpmn_xml"]


def check(client, xml, name="my_process.bpmn"):
    return client.post("/api/check_bpmn", params={"name": name}, content=xml).json()


def test_a_valid_model_is_stored_only_when_asked(client, xml):
    checked = check(client, xml)
    assert checked["errors"] == [] and checked["validation"]["bpmn_valid"] and checked["bpmn_xml"] == xml
    assert checked["resources"]["counts"]["nodes"] > 2 and checked["process_name"]
    assert client.get("/api/runs").json()["runs"] == []

    run_id = client.post("/api/runs", json={"bpmn_xml": xml, "name": "Mine", "filename": "my.bpmn"}).json()["run_id"]
    (row,) = client.get("/api/runs").json()["runs"]
    assert row["run_id"] == run_id and row["process_name"] == "Mine" and row["uploaded"] and row["nodes"] > 2
    run = client.get(f"/api/runs/{run_id}").json()
    assert run["bpmn_xml"] == xml and run["uploaded"] and run["warnings"] == []
    assert run["resources"] == checked["resources"] and run["source_document"] == "my.bpmn"


def test_a_stored_upload_works_like_other_diagrams_but_cannot_be_changed(client, provider, xml):
    run_id, other = (client.post("/api/runs", json={"bpmn_xml": x}).json()["run_id"]
                     for x in (xml, xml.replace('name="', 'name="My ', 1)))
    assert client.get("/api/compare", params={"a": run_id, "b": other}).status_code == 200
    copy = client.post(f"/api/runs/{run_id}/clone", json={"version": 1, "name": "Copy"}).json()["run_id"]
    assert client.get(f"/api/runs/{copy}").json()["uploaded"]

    provider.register("bpmn_chat", {"action": "answer", "reply": "Yes."})
    ask = {"message": "Is it?", "version": 1}
    assert client.post(f"/api/runs/{run_id}/chat", json=ask).json()["reply"] == "Yes."
    provider.register("bpmn_chat", {"action": "change", "reply": "Renames it.", "instructions": "Rename it."})
    refused = client.post(f"/api/runs/{run_id}/chat", json=ask)
    assert refused.status_code == 422 and "uploaded" in refused.json()["detail"]
    assert client.delete(f"/api/runs/{run_id}").status_code == 200


def _without_drawing(xml):
    start, end = xml.index("<bpmndi:BPMNDiagram"), xml.index("</bpmndi:BPMNDiagram>") + len("</bpmndi:BPMNDiagram>")
    return xml[:start] + xml[end:]


@pytest.mark.parametrize("change, message", [
    (lambda x: x[:200], "well-formed"),
    (lambda x: "<pnml/>", "not a BPMN"),
    (lambda x: "", "well-formed"),
    (lambda x: x.replace("<bpmn:definitions", '<!DOCTYPE x [<!ENTITY e "y">]><bpmn:definitions', 1), "DOCTYPE"),
    (lambda x: x.replace("<bpmn:startEvent", "<bpmn:nonsense", 1).replace("</bpmn:startEvent>", "</bpmn:nonsense>", 1), "schema"),
    (_without_drawing, "drawing"),
])
def test_a_bad_file_is_refused_with_the_reason(client, xml, change, message):
    bad = change(xml)
    errors = check(client, bad)["errors"]
    assert message in " ".join(errors)
    if bad:
        assert client.post("/api/runs", json={"bpmn_xml": bad}).status_code == 422
    assert client.get("/api/runs").json()["runs"] == []


def test_other_encodings_are_converted(xml):
    latin = xml.replace('encoding="UTF-8"', 'encoding="ISO-8859-1"').replace("encoding=\'UTF-8\'", 'encoding="ISO-8859-1"')
    latin = latin.replace('name="', 'name="Pati\u00ebnt ', 1).encode("iso-8859-1", "xmlcharrefreplace")
    checked = check_bpmn(latin)
    assert not checked.errors and "Pati\u00ebnt" in checked.xml and "ISO-8859-1" not in checked.xml
    assert not check_bpmn(b"\xef\xbb\xbf" + xml.encode()).errors   # UTF-8 with a byte order mark


def test_a_flow_through_a_send_task_or_boundary_event_is_connected():
    flow = """<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"><process id="p">
      <startEvent id="s"/><sendTask id="t"/><boundaryEvent id="b" attachedToRef="t"/><endEvent id="e"/><endEvent id="e2"/>
      <sequenceFlow id="f1" sourceRef="s" targetRef="t"/><sequenceFlow id="f2" sourceRef="t" targetRef="e"/>
      <sequenceFlow id="f3" sourceRef="b" targetRef="e2"/></process></definitions>"""
    assert check_connectivity(flow).ok
    assert not check_connectivity(flow.replace('<sequenceFlow id="f1" sourceRef="s" targetRef="t"/>', "")).ok
