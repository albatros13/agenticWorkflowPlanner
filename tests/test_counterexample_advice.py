"""Project/run access and freshness around the deferred advice endpoint."""
import json

import pytest
from fastapi.testclient import TestClient

import agents.coordinator.service as service_module
from agents.coordinator import handoff as H
from agents.eflint_verifier.advice import ExplainRequest
from .eflint_verifier._fake_service import FakeService
from .eflint_verifier.test_counterexamples import detailed_result, advice_provider, SUGGESTION
from .test_coordinator_eflint import build, project_in, USER, MESSAGE


@pytest.fixture
def setup(tmp_path, monkeypatch):
    fake = FakeService(detailed_result())
    coord = build(tmp_path, fake)
    pid = project_in(coord, "MODEL_READY_FOR_VERIFICATION")
    provider = advice_provider([SUGGESTION])
    coord.registry.get_for_intent("verify_eflint")._handler._provider = provider
    monkeypatch.setattr(service_module, "_coordinator", coord)
    checked = coord.handle_message(USER, MESSAGE, project_id=pid)
    run_id = checked.agent_result.output["run_id"]
    path = f"/coordinator/projects/{pid}/verification/{run_id}/advice"
    return coord, pid, checked, provider, TestClient(service_module.app), path


def test_diagram_is_returned_before_any_advice_and_endpoint_is_cached(setup):
    coord, pid, checked, provider, client, path = setup
    assert checked.agent_result.output["advice_available"]
    assert checked.agent_result.output["properties"][0]["traces"]
    assert not provider.calls
    state = coord.store.get(USER, pid).model_dump()
    for _ in range(2):
        response = client.post(path, params={"user_id": USER}, json={})
        assert response.status_code == 200
        assert response.json()["status"] == "available" and not response.json()["outdated"]
    assert len(provider.calls) == 1
    assert coord.store.get(USER, pid).model_dump() == state


def test_other_user_project_run_and_invalid_selection_are_refused(setup):
    coord, pid, checked, provider, client, path = setup
    assert client.post(path, params={"user_id": "other"}, json={}).status_code == 404
    other = project_in(coord, "MODEL_IN_PROGRESS")
    assert client.post(path.replace(pid, other), params={"user_id": USER}, json={}).status_code == 404
    assert client.post(path.replace(checked.agent_result.output["run_id"], "unknown"),
                       params={"user_id": USER}, json={}).status_code == 404
    for selection in ({"trace_index": -1}, {"property_index": 999}, {"trace_index": 999}):
        assert client.post(path, params={"user_id": USER}, json=selection).status_code == 422
    assert not provider.calls


def test_edit_before_or_during_advice_uses_old_sources_and_marks_outdated(setup):
    coord, pid, checked, provider, client, path = setup
    original = coord.handoff.load(pid, H.PETRI_NET_TEXT)
    generate = provider.generate_json
    def editing_provider(**kwargs):
        coord.handoff.save(pid, H.PETRI_NET_TEXT, "changed during advice")
        return generate(**kwargs)
    provider.generate_json = editing_provider
    reply = client.post(path, params={"user_id": USER}, json={}).json()
    assert reply["outdated"] and reply["status"] == "available"
    assert json.loads(provider.calls[0].prompt)["inputs"]["physical"]["source"] == original
    # A later request reuses the same advice but recalculates freshness.
    coord.handoff.save(pid, H.PETRI_NET_TEXT, original)
    assert not client.post(path, params={"user_id": USER}, json={}).json()["outdated"]


def test_standalone_snapshot_tracks_properties_but_not_process_changes(setup):
    coord, pid, checked, provider, _, _ = setup
    coord.handoff.save(pid, H.PROPERTIES_LTL, "Property original.")
    snapshot = coord._counterexample_snapshot(coord.store.get(USER, pid), standalone=True)
    result = checked.agent_result
    coord._remember_counterexample(coord.store.get(USER, pid), result, snapshot, standalone=True)
    selection = ExplainRequest(run_id=result.output["run_id"])
    coord.handoff.save(pid, H.PETRI_NET_TEXT, "new process")
    assert not coord.counterexample_advice(USER, pid, selection)["outdated"]
    coord.handoff.save(pid, H.PROPERTIES_LTL, "Property changed.")
    assert coord.counterexample_advice(USER, pid, selection)["outdated"]


def test_service_failure_does_not_erase_the_counterexample(setup):
    _, _, checked, provider, client, path = setup
    def unavailable(**kwargs):
        raise RuntimeError("provider offline")
    provider.generate_json = unavailable
    response = client.post(path, params={"user_id": USER}, json={})
    assert response.status_code == 200 and response.json()["status"] == "unavailable"
    assert checked.agent_result.output["verdict"] == "failed"
    assert checked.agent_result.output["properties"][0]["traces"][0]["replay_eflint"]
