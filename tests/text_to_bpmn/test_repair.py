"""Mistakes in the LLM's answer give a diagram with warnings, not an error (offline)."""
import copy
import json

import pytest

from agents.contract import AgentRequest
from agents.text_to_bpmn.agent import ENGINEER_PROCESS, TextToBpmnHandler
from agents.text_to_bpmn.chat import chat
from agents.text_to_bpmn.compare import read_bpmn
from agents.text_to_bpmn.runs import load_run
from agents.text_to_bpmn.versions import go_to

from .._bpmn_fixtures import TEXT, scripted_provider


@pytest.fixture(autouse=True)
def _runs(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNS_DIR", str(tmp_path / "runs"))


def answer(task="logic_interpretation"):
    return copy.deepcopy(scripted_provider()._single[task])


def generate(edit=None, *, logic=None, evidence=None):
    provider, data = scripted_provider(), logic if logic is not None else answer()
    if edit:
        data = edit(data) or data
    provider.register("logic_interpretation", data)
    if evidence:
        provider.register("evidence_extraction", evidence)
    result = TextToBpmnHandler(provider=provider).handle(AgentRequest(intent=ENGINEER_PROCESS, payload={"text": TEXT}))
    return result


def made(*args, **kw):
    result = generate(*args, **kw)
    assert result.ok, result.error
    assert result.output["validation"]["bpmn_valid"], result.output["validation"]
    return result.output


def said(output, *words):
    return [w for w in output["model_warnings"] if all(x in w for x in words)]


def test_a_good_answer_gives_no_warnings():
    assert made()["model_warnings"] == []


def test_relation_status_that_is_a_type():
    """The reported failure: status 'SEQUENCE'."""
    def edit(d):
        for r in d["relations"]:
            r["status"] = "SEQUENCE"

    out = made(edit)
    assert out["bpmn_xml"] == made()["bpmn_xml"]
    assert len(out["model_warnings"]) == 1 and said(out, "SEQUENCE", "more")  # one for all of them
    assert load_run(out["run_id"])["model_warnings"] == out["model_warnings"]


def first(d, kind):
    return next(e for e in d["elements"] if e["type"] == kind)


@pytest.mark.parametrize("kind, value", [("Activity", "ACTIVITY"), ("Activity", "userTask"), ("Start", "startEvent"),
                                         ("End", "End Event"), ("Decision", "exclusiveGateway")])
def test_other_names_of_types_are_understood(kind, value):
    def edit(d):
        first(d, kind)["type"] = value

    assert made(edit)["model_warnings"] == []


def test_unknown_values():
    def edit(d):
        first(d, "Activity").update(type="Blob", status="sure", confidence=85)
        first(d, "Decision").update(gateway_kind="maybe")
        d["relations"][0]["type"] = "leads to"

    out = made(edit)
    assert said(out, "Blob") and said(out, "sure") and said(out, "maybe") and said(out, "leads to")


def test_unsupported_elements_are_marked():
    def edit(d):
        first(d, "Activity")["evidence_refs"] = ["E99"]

    out = made(edit)
    assert said(out, "Not supported by the source") and said(out, "statements that are not in the source")
    id_ = first(answer(), "Activity")["id"]
    element = next(e for e in out["resources"]["elements"] if e["id"] == id_)
    assert element["status"] == "AMBIGUOUS" and element["evidence_refs"] == []


def test_connections_to_nowhere_are_left_out_and_names_are_understood():
    def edit(d):
        a = first(d, "Activity")
        for r in d["relations"]:
            if r["source"] == a["id"]:
                r["source"] = a["name"]
        d["relations"].append({"id": "x", "type": "sequence", "source": a["id"], "target": "ghost"})

    out = made(edit)
    assert out["bpmn_xml"] == made()["bpmn_xml"]
    assert said(out, "unknown element", "ghost")


def test_missing_condition_and_double_ids():
    def edit(d):
        for r in d["relations"]:
            r["id"] = "same"
            if r["type"] == "conditional":
                r["condition"] = ""
        d["elements"].append({**first(d, "Activity"), "name": "Another step"})

    out = made(edit)
    assert said(out, "condition is missing") and said(out, "same id", "Another step")
    assert len(read_bpmn(out["bpmn_xml"]).nodes) == len(read_bpmn(made()["bpmn_xml"]).nodes) + 1


def test_wrong_shapes():
    def edit(d):
        first(d, "Activity").update(
            evidence_refs="E1", actor=["x"], gateway_kind="XOR", is_exception="perhaps", conditions=None,
            thresholds=["25%", {"measure": "IPSS", "operator": ">=", "value": "a quarter"}],
            temporal_constraints={"kind": "within", "value": None, "unit": "month"})
        d["elements"] += ["nonsense", {"type": "Activity"}, {}]
        d["relations"] += [None, {}]
        d["actors"] = "Nurse"
        d["uncertainties"] = [{"a": 1}, "Unclear."]

    out = made(edit)
    for words in (["elements", "left out"], ["threshold", "25%"], ["threshold", "a quarter"], ["time limit"],
                  ["is exception"], ["gateway too"], ["no name"]):
        assert said(out, *words), (words, out["model_warnings"])


def test_characters_that_xml_does_not_allow():
    def edit(d):
        first(d, "Activity")["name"] += "\x01\x00"
        d["name"] = "Follow\x02-up"

    assert made(edit)["model_warnings"] == []


def test_lists_as_json_text():
    def edit(d):
        d["elements"], d["relations"] = json.dumps(d["elements"]), json.dumps(d["relations"])

    assert made(edit)["model_warnings"] == []


@pytest.mark.parametrize("logic", [{}, {"elements": []}, {"elements": "none"}, {"elements": 3, "relations": 4}])
def test_without_steps_there_is_no_diagram(logic):
    result = generate(logic=logic)
    assert not result.ok and "no process steps" in result.error


def test_statements_without_a_source_are_not_used():
    items = answer("evidence_extraction")["items"]
    items[0]["source_chunk_id"] = "nowhere"
    items[0]["text"] = "Invented."
    items[1].update(source_chunk_id="nowhere", text="if improvement is at least 25%, continue treatment.", confidence="high")
    out = made(evidence={"items": [*items, {"id": "E9"}, "x"]})
    assert said(out, "where in the source", "Invented")
    assert [e["id"] for e in out["resources"]["evidence"]] == [items[1]["id"], items[2]["id"]]


def test_a_change_warns_too_and_undo_takes_it_back():
    provider = scripted_provider()
    run = TextToBpmnHandler(provider=provider).handle(
        AgentRequest(intent=ENGINEER_PROCESS, payload={"text": TEXT})).output["run_id"]
    changed = answer()
    first(changed, "Activity")["name"] = "Something else"
    changed["relations"][0]["status"] = "SEQUENCE"
    provider.register("bpmn_chat", {"action": "change", "reply": "Renames it.", "instructions": "Rename it."})
    provider.register("process_revision", changed)
    reply = chat(provider, run, "Rename it")["reply"]
    assert "SEQUENCE" in reply and "SEQUENCE" in load_run(run)["model_warnings"][0]
    go_to(run, 1)
    assert load_run(run)["model_warnings"] == []
