"""Comparing two BPMN models: the pairing, the agent intent and the demo endpoints (offline)."""
import pytest
from fastapi.testclient import TestClient

import agents.text_to_bpmn.demo.main as demo
from agents.contract import AgentRequest
from agents.text_to_bpmn.agent import COMPARE_BPMN, ENGINEER_PROCESS, TextToBpmnHandler
from agents.text_to_bpmn.compare import InvalidBpmn, compare_bpmn, explain_comparison
from agents.text_to_bpmn.pipeline.llm.base import LLMError
from agents.text_to_bpmn.pipeline.llm.mock import ScriptedLLMProvider

from .._bpmn_fixtures import TEXT, scripted_provider

NS = 'xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"'


def bpmn(nodes: str, flows: str, lanes: str = "") -> str:
    """nodes: "id:tag:name; ...", flows: "a>b?condition; ...", lanes: "name:id,id; ..."."""
    def split(s):
        return [x.strip() for x in s.split(";") if x.strip()]
    body = "<laneSet id='ls'>" + "".join(
        f"<lane id='l{i}' name='{x.split(':')[0]}'>" + "".join(f"<flowNodeRef>{r}</flowNodeRef>" for r in x.split(":")[1].split(","))
        + "</lane>" for i, x in enumerate(split(lanes))) + "</laneSet>"
    for x in split(nodes):
        i, tag, name = x.split(":")
        body += f"<{tag} id='{i}' name='{name}'/>"
    for n, x in enumerate(split(flows)):
        ends, _, condition = x.partition("?")
        s, t = ends.split(">")
        inner = f"<conditionExpression>{condition}</conditionExpression>" if condition else ""
        body += f"<sequenceFlow id='f{n}' sourceRef='{s}' targetRef='{t}'>{inner}</sequenceFlow>"
    return f"<definitions {NS}><process id='p'>{body}</process></definitions>"


BASE = bpmn("s:startEvent:Order received; t1:task:Check stock; t2:task:Ship order; e:endEvent:Done", "s>t1; t1>t2; t2>e",
            "Clerk: s,t1,t2,e".replace(" ", ""))


def pairs(result, what="elements"):
    key = "name" if what != "connections" else "id"
    return {(r["a"] and r["a"][key], r["b"] and r["b"][key]): r["status"] for r in result[what]}


def test_a_model_equals_itself():
    result = compare_bpmn(BASE, BASE)
    assert result["identical"] and result["summary"]["elements"] == {"matched": 4, "different": 0, "only_a": 0, "only_b": 0}


def test_other_ids_and_punctuation_do_not_matter():
    other = bpmn("x1:startEvent:Order received; x2:task:check-stock; x3:task:Ship order.; x4:endEvent:Done", "x1>x2; x2>x3; x3>x4",
                 "Clerk:x1,x2,x3,x4")
    assert compare_bpmn(BASE, other)["identical"]


def test_added_step():
    other = bpmn("s:startEvent:Order received; t1:task:Check stock; n:task:Pack; t2:task:Ship order; e:endEvent:Done",
                 "s>t1; t1>n; n>t2; t2>e", "Clerk:s,t1,n,t2,e")
    there, back = compare_bpmn(BASE, other), compare_bpmn(other, BASE)
    assert pairs(there)[(None, "Pack")] == "only_b" and pairs(back)[("Pack", None)] == "only_a"
    assert there["summary"]["elements"] == {"matched": 4, "different": 0, "only_a": 0, "only_b": 1}
    assert there["summary"]["connections"] == {"matched": 2, "different": 0, "only_a": 1, "only_b": 2}
    assert not there["identical"]


def test_differences_of_a_pair():
    other = bpmn("s:startEvent:Order received; t1:userTask:Check the stock; t2:task:Ship order; e:endEvent:Done",
                 "s>t1; t1>t2?in stock; t2>e", "Clerk:s,t1,e; Courier:t2")
    result = compare_bpmn(BASE, other)
    rows = {r["a"]["id"]: r for r in result["elements"]}
    assert [(d["field"], d["a"], d["b"]) for d in rows["t1"]["differences"]] == [
        ("name", "Check stock", "Check the stock"), ("type", "task", "userTask")]
    assert [(d["field"], d["b"]) for d in rows["t2"]["differences"]] == [("actor", "Courier")]
    assert rows["s"]["status"] == "matched"
    (flow,) = [r for r in result["connections"] if r["status"] == "different"]
    assert flow["differences"] == [{"field": "condition", "a": "", "b": "in stock"}]
    assert pairs(result, "actors") == {("Clerk", "Clerk"): "matched", (None, "Courier"): "only_b"}


def test_ids_that_agree_by_chance_are_ignored():
    other = bpmn("s:startEvent:Order received; t2:task:Check stock; t1:task:Ship order; e:endEvent:Done", "s>t2; t2>t1; t1>e",
                 "Clerk:s,t1,t2,e")
    assert compare_bpmn(BASE, other)["identical"]


def test_ids_tie_a_revised_model_to_its_original():
    other = BASE.replace("Ship order", "Zzz")
    (row,) = [r for r in compare_bpmn(BASE, other)["elements"] if r["status"] != "matched"]
    assert row["status"] == "different" and row["a"]["id"] == row["b"]["id"] == "t2"


def test_a_renamed_step_is_found_by_its_place():
    other = bpmn("x1:startEvent:Order received; x2:task:Verify availability; x3:task:Ship order; x4:endEvent:Done",
                 "x1>x2; x2>x3; x3>x4", "Clerk:x1,x2,x3,x4")
    assert pairs(compare_bpmn(BASE, other))[("Check stock", "Verify availability")] == "different"


def test_equal_names_are_paired_by_their_surroundings():
    a = bpmn("s:startEvent:S; g:exclusiveGateway:Kind; a:task:Pay; b:task:Wait; r1:task:Review; r2:task:Review",
             "s>g; g>a; g>b; a>r1; b>r2")
    b = bpmn("s:startEvent:S; g:exclusiveGateway:Kind; a:task:Wait; b:task:Pay; q1:task:Review; q2:task:Review",
             "s>g; g>a; g>b; a>q1; b>q2")
    assert compare_bpmn(a, b)["identical"]


def test_unrelated_models_and_sorts_are_not_paired():
    other = bpmn("x1:startEvent:Alarm; x2:exclusiveGateway:Check stock; x3:endEvent:Over", "x1>x2; x2>x3")
    got = pairs(compare_bpmn(BASE, other))
    assert got[("Check stock", None)] == "only_a" and got[(None, "Check stock")] == "only_b"


def test_empty_and_invalid_models():
    assert compare_bpmn(bpmn("", ""), bpmn("", ""))["identical"]
    for bad in ("", "hello", "<a/>", "<definitions/>"):
        with pytest.raises(InvalidBpmn):
            compare_bpmn(BASE, bad)


def test_no_external_entities():
    evil = '<!DOCTYPE d [<!ENTITY x SYSTEM "file:///etc/hostname">]>' + bpmn("s:startEvent:S", "").replace(
        "name='S'/>", "name='S'><documentation>&x;</documentation></startEvent>")
    compare_bpmn(evil, evil)  # neither read nor an error


ANSWER = {"summary": "B also packs.", "differences": [
    {"title": "Packing", "explanation": "B packs first.", "importance": "high"},
    {"title": "Odd", "explanation": "x", "importance": "huge"}, {"explanation": "untitled"}, "junk"]}


def test_explanation_is_based_on_the_comparison_and_cleaned_up():
    provider = ScriptedLLMProvider({"bpmn_comparison": ANSWER})
    other = BASE.replace("Ship order", "Send order")
    got = explain_comparison(provider, compare_bpmn(BASE, other), name_a="One", name_b="Two")
    assert got["summary"] == "B also packs."
    assert [(d["title"], d["importance"]) for d in got["differences"]] == [("Packing", "high"), ("Odd", "medium")]
    prompt = provider.calls[-1].prompt
    assert "Model A: One" in prompt and 'A: task "Ship order" (by Clerk) / B: task "Send order" (by Clerk)' in prompt
    with pytest.raises(LLMError):
        explain_comparison(ScriptedLLMProvider({"bpmn_comparison": {"differences": []}}), compare_bpmn(BASE, other))


def _handle(payload, provider=None):
    return TextToBpmnHandler(provider=provider).handle(AgentRequest(intent=COMPARE_BPMN, payload=payload))


def test_agent_compares_two_documents():
    assert TextToBpmnHandler().manifest().serves(COMPARE_BPMN)
    result = _handle({"bpmn_a": BASE, "bpmn_b": BASE})
    assert result.ok and result.output["comparison"]["identical"] and "explanation" not in result.output
    explained = _handle({"bpmn_a": BASE, "bpmn_b": BASE, "explain": True}, ScriptedLLMProvider({"bpmn_comparison": ANSWER}))
    assert explained.output["explanation"]["summary"] == "B also packs." and explained.output["provider"] == "mock"


@pytest.mark.parametrize("payload", [{}, {"bpmn_a": BASE}, {"bpmn_a": BASE, "bpmn_b": "x"}, {"run_ids": ["nope", "nope"]},
                                     {"run_ids": ["a"]}, {"run_ids": ["../x", "../y"]}, {"run_ids": "ab"},
                                     {"run_ids": [None, 3]}])
def test_agent_reports_bad_input(payload, tmp_path, monkeypatch):
    monkeypatch.setenv("RUNS_DIR", str(tmp_path))
    result = _handle(payload)
    assert not result.ok and result.error


def test_demo_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNS_DIR", str(tmp_path))
    a, b = (TextToBpmnHandler(provider=scripted_provider()).handle(
        AgentRequest(intent=ENGINEER_PROCESS, payload={"text": TEXT})).output["run_id"] for _ in range(2))
    client = TestClient(demo.app)

    def no_llm(settings):
        raise LLMError("no key")
    monkeypatch.setattr(demo, "_select_provider", no_llm)
    data = client.get("/api/compare", params={"a": a, "b": b}).json()  # needs no LLM
    assert data["comparison"]["identical"] and data["a"]["run_id"] == a and data["b"]["run_id"] == b
    assert data["a"]["process_name"] == "Follow-up" and "<bpmn:definitions" in data["b"]["bpmn_xml"]
    assert client.get("/api/compare", params={"a": a, "b": "nope"}).status_code == 422
    assert client.get("/api/compare", params={"a": a}).status_code == 422
    assert client.post("/api/compare/explain", json={"a": a, "b": b}).status_code == 503

    monkeypatch.setattr(demo, "_select_provider", lambda settings: ScriptedLLMProvider({"bpmn_comparison": ANSWER}))
    got = client.post("/api/compare/explain", json={"a": a, "b": b}).json()
    assert got["explanation"]["summary"] == "B also packs." and got["provider"] == "mock"
    monkeypatch.setattr(demo, "_select_provider", lambda settings: ScriptedLLMProvider({}))
    assert client.post("/api/compare/explain", json={"a": a, "b": b}).status_code == 422
