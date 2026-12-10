"""Chatting about a stored model, its versions (undo, redo, clone) and the demo endpoints (offline)."""
import copy
import json

import pytest
from fastapi.testclient import TestClient

import agents.text_to_bpmn.demo.main as demo
from agents.contract import AgentRequest
from agents.text_to_bpmn.agent import DISCUSS_PROCESS, ENGINEER_PROCESS, TextToBpmnHandler
from agents.text_to_bpmn.pipeline.llm.base import LLMError
from agents.text_to_bpmn.runs import delete_run, list_runs, load_run
from agents.text_to_bpmn.versions import chat_log, go_to, history

from .._bpmn_fixtures import TEXT, scripted_provider


@pytest.fixture
def provider(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNS_DIR", str(tmp_path / "runs"))
    provider = scripted_provider()
    monkeypatch.setattr(demo, "_select_provider", lambda settings: provider)
    return provider


@pytest.fixture
def run_id(provider):
    return TextToBpmnHandler(provider=provider).handle(
        AgentRequest(intent=ENGINEER_PROCESS, payload={"text": TEXT})).output["run_id"]


@pytest.fixture
def client():
    return TestClient(demo.app)


def saved(run_id, name="ir"):
    import os
    from pathlib import Path
    return json.loads((Path(os.environ["RUNS_DIR"]) / run_id / f"{name}.json").read_text())["data"]


def script_change(provider, run_id, edit):
    draft = copy.deepcopy(saved(run_id))
    edit(draft)
    provider.register("bpmn_chat", {"action": "change", "reply": "Renames a step.", "instructions": "Rename it."})
    provider.register("process_revision", draft)


def rename(name):
    def edit(draft):
        draft["elements"][1]["name"] = name
    return edit


def say(client, run_id, message="Please rename it", version=None):
    version = version or history(run_id)["current"]
    return client.post(f"/api/runs/{run_id}/chat", json={"message": message, "version": version})


def change(client, provider, run_id, name):
    script_change(provider, run_id, rename(name))
    resp = say(client, run_id, f"to {name}")
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_a_question_is_answered_and_changes_nothing(client, provider, run_id):
    provider.register("bpmn_chat", {"action": "answer", "reply": "The family physician."})
    before = load_run(run_id)
    got = say(client, run_id, "Who assesses?").json()
    assert (got["action"], got["reply"], got["version"]) == ("answer", "The family physician.", None)
    assert load_run(run_id) == before and len(history(run_id)["versions"]) == 1
    prompt = provider.calls[-1].prompt
    assert "Who assesses?" in prompt and "Assess IPSS" in prompt and "refer back to the urologist" in prompt
    say(client, run_id, "And who refers?")
    assert "assistant: The family physician." in provider.calls[-1].prompt
    assert [m["text"] for m in client.get(f"/api/runs/{run_id}").json()["chat"]] == [
        "Who assesses?", "The family physician.", "And who refers?", "The family physician."]


def test_a_change_makes_a_version_in_the_same_run(client, provider, run_id):
    got = change(client, provider, run_id, "Score IPSS")
    assert got["version"] == 2 and "Score IPSS" in got["run"]["bpmn_xml"]
    assert "Changed “Assess IPSS”: name “Assess IPSS” → “Score IPSS”." in got["reply"]
    assert "Rename it." in next(c.prompt for c in provider.calls if c.task == "process_revision")
    assert got["run"]["history"]["undo"] == 1 and got["run"]["history"]["redo"] is None
    assert [m["version"] for m in got["run"]["chat"]] == [None, 2]
    (row,) = list_runs()
    assert row["run_id"] == run_id and row["versions"] == 2
    assert saved(run_id)["elements"][1]["evidence_refs"][-1] == f"edit_{run_id}_v2"


def test_undo_redo_and_branches(client, provider, run_id):
    def move(version):
        base = history(run_id)["current"]
        return client.post(f"/api/runs/{run_id}/version", json={"version": version, "base": base}).json()
    original = load_run(run_id)
    v2 = change(client, provider, run_id, "Two")["run"]
    v3 = change(client, provider, run_id, "Three")["run"]
    assert move(2)["bpmn_xml"] == v2["bpmn_xml"]
    first = move(1)
    assert {k: first[k] for k in original} == original  # everything, not just the diagram
    assert (first["history"]["undo"], first["history"]["redo"]) == (None, 2)
    assert move(3)["resources"] == v3["resources"]      # jumping ahead
    move(2)
    move(1)
    v4 = change(client, provider, run_id, "Four")["run"]["history"]
    assert (v4["current"], v4["undo"], v4["redo"]) == (4, 1, None)
    assert move(1)["history"]["redo"] == 4              # the newest branch
    assert move(3)["bpmn_xml"] == v3["bpmn_xml"]        # the other one is still there
    move(2)
    assert move(1)["history"]["redo"] == 2


def test_versions_with_and_without_decision_tables(client, provider, run_id):
    assert load_run(run_id)["dmn_xml"]

    def simple(draft):
        draft["elements"] = [e for e in draft["elements"] if e["id"] in ("S", "A1", "E")]
        draft["relations"] = [{"id": "x", "type": "sequence", "source": "S", "target": "A1"},
                              {"id": "y", "type": "sequence", "source": "A1", "target": "E"}]
    script_change(provider, run_id, simple)
    got = say(client, run_id).json()
    assert got["run"]["dmn_xml"] is None and "Removed:" in got["reply"]
    go_to(run_id, 1)
    assert load_run(run_id)["dmn_xml"]
    go_to(run_id, 2)
    assert load_run(run_id)["dmn_xml"] is None


def test_a_failed_change_leaves_everything_as_it_was(client, provider, run_id):
    before = load_run(run_id)

    def broken(draft):
        draft["relations"][0]["target"] = "nowhere"
    for edit in (broken, lambda d: d.update(elements=[], relations=[])):
        script_change(provider, run_id, edit)
        resp = say(client, run_id)
        assert resp.status_code == 422 and "not changed" in resp.json()["detail"]
    script_change(provider, run_id, lambda d: None)
    got = say(client, run_id).json()
    assert got["version"] is None and "Nothing in the model had to change." in got["reply"]
    assert load_run(run_id) == before and len(history(run_id)["versions"]) == 1 and len(chat_log(run_id)) == 2


def test_clone_any_version(client, provider, run_id):
    v1 = load_run(run_id)
    change(client, provider, run_id, "Two")
    new = client.post(f"/api/runs/{run_id}/clone", json={"version": 1, "name": "Mine"}).json()["run_id"]
    got = client.get(f"/api/runs/{new}").json()
    assert got["process_name"] == "Mine" and got["warnings"] == []
    for key in ("bpmn_xml", "dmn_xml", "resources", "source_text", "provider"):
        assert got[key] == v1[key], key
    assert got["chat"] == [] and len(got["history"]["versions"]) == 1
    change(client, provider, new, "Other")            # the two are independent
    assert "Other" not in load_run(run_id)["bpmn_xml"] and history(run_id)["current"] == 2
    delete_run(run_id)
    assert "Other" in load_run(new)["bpmn_xml"] and list_runs()[0]["process_name"] == "Mine"
    unnamed = client.post(f"/api/runs/{new}/clone", json={"version": 2, "name": " "}).json()["run_id"]
    assert load_run(unnamed)["process_name"] == "Mine" and "Other" in load_run(unnamed)["bpmn_xml"]


def test_outdated_unknown_and_bad_requests(client, provider, run_id):
    change(client, provider, run_id, "Two")
    url = f"/api/runs/{run_id}"
    assert say(client, run_id, version=1).status_code == 409
    assert client.post(f"{url}/version", json={"version": 1, "base": 1}).status_code == 409
    assert client.post(f"{url}/version", json={"version": 9, "base": 2}).status_code == 409
    assert client.post(f"{url}/clone", json={"version": 9}).status_code == 409
    assert client.post(f"{url}/chat", json={"message": "", "version": 2}).status_code == 422
    for path, body in (("chat", {"message": "x", "version": 1}), ("version", {"version": 1, "base": 1}),
                       ("clone", {"version": 1})):
        assert client.post(f"/api/runs/nope/{path}", json=body).status_code == 404
    assert len(list_runs()) == 1


def test_changes_and_deletion_while_the_llm_is_busy(client, provider, run_id, monkeypatch):
    change(client, provider, run_id, "Two")
    script_change(provider, run_id, rename("Three"))
    real, during = provider.generate_json, {}

    def slow(**kwargs):
        if kwargs["task"] == "process_revision":
            during["do"]()
        return real(**kwargs)
    monkeypatch.setattr(provider, "generate_json", slow)
    during["do"] = lambda: go_to(run_id, 1)
    assert say(client, run_id).status_code == 422
    assert history(run_id)["current"] == 1 and len(history(run_id)["versions"]) == 2
    during["do"] = lambda: delete_run(run_id)
    assert say(client, run_id).status_code == 422
    assert list_runs() == []


def test_a_project_can_revise_its_copy_of_an_older_version(client, provider, run_id):
    """The coordinator finds the run by the BPMN it holds, also if another version is shown now."""
    held = load_run(run_id)["bpmn_xml"]
    draft = copy.deepcopy(saved(run_id))
    change(client, provider, run_id, "Two")
    draft["elements"][1]["name"] = "From the project"
    provider.register("process_revision", draft)
    result = TextToBpmnHandler(provider=provider).handle(AgentRequest(intent=ENGINEER_PROCESS, payload={
        "current_artifact": held, "run_ids": [run_id], "change_instructions": "Rename"}))
    assert result.ok, result.error
    assert "Assess IPSS" in provider.calls[-1].prompt.split("EXISTING PROCESS:")[1]
    assert "Two" not in provider.calls[-1].prompt


def test_agent_reports_bad_input(provider, run_id):
    handler = TextToBpmnHandler(provider=provider)
    assert handler.manifest().serves(DISCUSS_PROCESS)
    for payload in ({}, {"run_id": run_id}, {"message": "x"}, {"run_id": run_id, "message": " "}, {"run_id": "../x", "message": "x"},
                    {"run_id": run_id, "message": "x"}):  # the last: the LLM fails
        result = handler.handle(AgentRequest(intent=DISCUSS_PROCESS, payload=payload))
        assert not result.ok and result.error


def test_no_llm(client, run_id, monkeypatch):
    def no_llm(settings):
        raise LLMError("no key")
    monkeypatch.setattr(demo, "_select_provider", no_llm)
    assert say(client, run_id).status_code == 503


def test_a_fresh_result_can_be_discussed(client, provider):
    got = client.post("/api/generate", json={"text": TEXT}).json()
    assert got["history"]["current"] == 1 and got["chat"] == [] and got["process_name"] == "Follow-up"
