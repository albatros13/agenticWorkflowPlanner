"""The agent, the HTTP service, the command line, the demo and the coordinator's routing."""
import subprocess
import sys

import pytest

pytest.importorskip("lxml")

from fastapi.testclient import TestClient

from agents.contract import AgentRegistry, AgentRequest, InProcessAgent
from agents.coordinator import intent as I
from agents.coordinator.coordinator import Coordinator
from agents.coordinator.handoff import ModelHandoff
from agents.coordinator.intent import HeuristicIntentClassifier
from agents.coordinator.projects.json_store import JsonProjectStore
from agents.coordinator.state.machine import StateMachine
from agents.paths import AGENTS_CONFIG, PROJECT_STATES_CONFIG
from agents.petriflow_generator.agent import GENERATE_PETRIFLOW, PetriflowGeneratorHandler
from agents.petriflow_generator.config import Limits
from agents.petriflow_generator.demo import main as demo
from agents.petriflow_generator.from_bpmn_run import main as cli
from agents.petriflow_generator.model import read_xml
from agents.text_to_bpmn.pipeline.pipeline.artifacts import ArtifactStore

from .._ir_fixtures import xor_threshold
from ._samples import DEADLOCK, MINIMAL, XOR, xor

client = TestClient(demo.app)


def invoke(payload, **kw):
    return PetriflowGeneratorHandler(**kw).handle(AgentRequest(intent=GENERATE_PETRIFLOW, payload=payload))


@pytest.fixture
def run(tmp_path):
    store = ArtifactStore.new_run(tmp_path / "bpmn_runs", "run_good")
    store.save("ir", xor_threshold())
    store.save("bpmn", XOR)
    return "run_good"


def saved(xml=XOR, name="Net"):
    out = invoke({"bpmn_xml": xml, "model_name": name}).output
    return out["petriflow_ref"]


def test_agent(tmp_path):
    result = invoke({"bpmn_xml": XOR, "model_name": "Request"})
    out = result.output
    assert result.ok and result.artifacts_ref == out["petriflow_ref"]
    assert out["process_name"] == "Request" and out["validation"]["soundness"] == "passed"
    assert read_xml(out["petriflow"]).title == "Request"
    assert (tmp_path / "petriflow_runs" / out["petriflow_ref"] / "model.xml").read_text() == out["petriflow"]
    assert invoke({"text_to_bpmn_ir": xor_threshold().model_dump(mode="json")}).ok


def test_an_unsound_model_is_still_made():
    result = invoke({"bpmn_xml": DEADLOCK})
    assert result.ok and result.output["validation"]["soundness"] == "failed"


def test_agent_errors():
    assert "a BPMN model is needed" in invoke({"text": "a process"}).error  # what the coordinator forwards by default
    assert "unsupported_bpmn_element" in invoke({"bpmn_xml": MINIMAL.replace("<task", "<callActivity")}).error
    assert "input_too_large" in invoke({"bpmn_xml": MINIMAL}, limits=Limits(max_input_bytes=10)).error
    assert "Unsupported intent" in PetriflowGeneratorHandler().handle(AgentRequest(intent="x", payload={})).error


def test_registered():
    registry = AgentRegistry.from_config(AGENTS_CONFIG, handlers={"petriflow_generator": PetriflowGeneratorHandler()})
    assert registry.get_for_intent(GENERATE_PETRIFLOW).manifest().serves(GENERATE_PETRIFLOW)


def test_service():
    from agents.petriflow_generator.service import app

    c = TestClient(app)
    assert c.post("/generate", json={"bpmn_xml": XOR}).json()["status"] == "succeeded"
    assert c.post("/generate", json={"bpmn_xml": "<x/>"}).status_code == 422
    assert c.get("/agent/manifest").json()["name"] == "petriflow_generator"


def test_does_not_need_pm4py():  # AGPL
    code = "import sys, agents.petriflow_generator.demo.main, agents.petriflow_generator.service; assert 'pm4py' not in sys.modules"
    subprocess.run([sys.executable, "-c", code], check=True)


def test_command_line(run, tmp_path, capsys):
    assert cli([]) == 0 and "run_good" in capsys.readouterr().out
    assert cli([run, "--out", str(tmp_path / "out")]) == 0
    assert read_xml((tmp_path / "out" / "run_good.petriflow.xml").read_text()).title == xor_threshold().name
    assert cli([run, "--source", "ir"]) == 0
    assert cli(["nope"]) == 2


# --- demo ------------------------------------------------------------------------------------
def test_generate_list_and_delete(run, tmp_path):
    assert [r["run_id"] for r in client.get("/api/bpmn_runs").json()["runs"]] == [run]
    ref = client.post("/api/convert", json={"run_id": run}).json()["ref"]
    (row,) = client.get("/api/models").json()["models"]
    assert (row["ref"], row["source_run_id"], row["source_current"]) == (ref, run, True)
    ArtifactStore.new_run(tmp_path / "bpmn_runs", run).save("bpmn", MINIMAL)
    assert client.get("/api/models").json()["models"][0]["source_current"] is False
    data = client.get(f"/api/models/{ref}").json()
    assert data["xml"] == client.get(f"/api/models/{ref}/xml").text and data["validation"]["soundness"] == "passed"
    assert client.delete(f"/api/models/{ref}").json() == {"deleted": ref}
    assert client.get("/api/models").json()["models"] == []
    assert client.get(f"/api/models/{ref}").status_code == 404


def test_generate_errors(tmp_path):
    ArtifactStore.new_run(tmp_path / "bpmn_runs", "bad").save("bpmn", MINIMAL.replace("<task", "<callActivity"))
    response = client.post("/api/convert", json={"run_id": "bad"})
    assert response.status_code == 422 and "callActivity" in response.json()["detail"]
    assert client.post("/api/convert", json={"run_id": "nope"}).status_code == 404
    assert client.post("/api/convert", json={"run_id": "../x"}).status_code == 422


def test_the_page_gets_what_it_shows():
    model = client.get(f"/api/models/{saved(xor())}").json()["model"]
    gate = next(t for t in model["transitions"] if t["id"] == "G")
    assert gate["roles"] == ["Staff"] and gate["options"] == [{"key": "go_y", "label": "yes"}, {"key": "go_n", "label": "no"}]
    assert sorted(a["label"] for a in model["arcs"]) == ["no", "yes"]


def test_upload():
    xml = client.get(f"/api/models/{saved()}").json()["xml"]
    assert client.post("/api/check", json={"xml": xml}).json()["validation"]["soundness"] == "passed"
    ref = client.post("/api/models", json={"xml": xml, "name": "Mine"}).json()["ref"]
    data = client.get(f"/api/models/{ref}").json()
    assert (data["name"], data["xml"]) == ("Mine", xml)
    for path in ("/api/check", "/api/models"):
        response = client.post(path, json={"xml": "<document/>"})
        assert response.status_code == 422 and "schema" in response.json()["detail"]


def test_an_uploaded_model_with_other_arcs_is_not_checked():
    xml = client.get(f"/api/models/{saved()}").json()["xml"].replace("<type>regular</type>", "<type>read</type>", 1)
    assert client.post("/api/check", json={"xml": xml}).json()["validation"]["soundness"] == "not_checked"


def test_compare():
    a, b = saved(xor()), saved(xor(no="otherwise").replace("Accept", "Accept it"))
    same = client.get("/api/compare", params={"a": a, "b": saved(xor())}).json()
    assert same["comparison"]["identical"] and same["a"]["xml"]
    c = client.get("/api/compare", params={"a": a, "b": b}).json()["comparison"]
    assert [r["differences"] for r in c["elements"] if r["status"] != "matched"] == [[{"field": "name", "a": "Accept", "b": "Accept it"}]]
    (row,) = [r for r in c["connections"] if r["status"] != "matched"]
    assert row["differences"] == [{"field": "condition", "a": "no", "b": "otherwise"}]
    arcs = {arc.id for arc in read_xml(client.get(f"/api/models/{a}").json()["xml"]).arcs}
    assert set(row["a"]["id"].split()) <= arcs


def test_explain(monkeypatch):
    from agents.text_to_bpmn.pipeline.llm.mock import ScriptedLLMProvider

    provider = ScriptedLLMProvider({"petriflow_comparison": {"summary": "Alike.", "differences": []}})
    monkeypatch.setattr(demo, "_select_provider", lambda: provider)
    response = client.post("/api/compare/explain", json={"a": saved(XOR, "One"), "b": saved(xor(), "Two")})
    assert response.json()["explanation"]["summary"] == "Alike."
    assert "Model A: One" in provider.calls[0].prompt


# --- coordinator -----------------------------------------------------------------------------
@pytest.fixture
def coordinator(tmp_path):
    return Coordinator(registry=AgentRegistry(agents={"petriflow_generator": InProcessAgent(PetriflowGeneratorHandler())},
                                              intent_map={I.GENERATE_PETRIFLOW: "petriflow_generator"}),
                       store=JsonProjectStore(tmp_path / "projects"), machine=StateMachine.from_config(PROJECT_STATES_CONFIG),
                       classifier=HeuristicIntentClassifier(registered_intents=[I.GENERATE_PETRIFLOW]),
                       handoff=ModelHandoff(tmp_path / "handoff"))


@pytest.mark.parametrize("text, intent", [
    ("Generate Petriflow", I.GENERATE_PETRIFLOW), ("Translate the model into a Petriflow model", I.GENERATE_PETRIFLOW),
    ("Export it for Netgrif", I.GENERATE_PETRIFLOW), ("Translate the model into a Petri net", I.GENERATE_PETRI_NET)])
def test_intent(text, intent):
    assert HeuristicIntentClassifier().classify(text).intent == intent


def test_coordinator_uses_the_bpmn_in_the_message(coordinator):
    response = coordinator.handle_message("u@example.com", f"Make a Petriflow model of this:\n{DEADLOCK}")
    assert response.intent == I.GENERATE_PETRIFLOW and response.agent_result.ok
    assert "gets stuck at “Both”" in response.reply and response.agent_result.artifacts_ref in response.reply


def test_coordinator_asks_for_a_model(coordinator):
    response = coordinator.handle_message("u@example.com", "Generate Petriflow")
    assert response.needs_input and "BPMN model" in response.reply
