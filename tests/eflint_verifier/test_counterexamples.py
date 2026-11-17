"""Counterexample data, deterministic export and isolated optional advice."""
import copy
import json

import pytest

from agents.contract import AgentRequest
from agents.eflint_verifier.agent import EflintVerifierHandler
from agents.eflint_verifier.traces import property_result
from agents.text_to_bpmn.pipeline.llm.mock import ScriptedLLMProvider
from ._fake_service import CE, CHECKS, NORMS, PROCESS_PN, RULES, FakeService, make_handler


def state(index, labels=(), observations=()):
    return {"state": index, "labels": [{"operation": op, "target": target} for op, target in labels],
            "observations": list(observations)}


def detailed_result():
    return {"results": [{"id": "never-finish", "outcome": "counterexample", "bound": 2,
        "completion": None, "traces": [{
            "physical": {"states": [state(0, [("trigger", "begin")], [{"kind": "numeric", "name": "ready", "value": 1}]),
                                    state(1, [("trigger", "finish")]), state(2)]},
            "normative": {"states": [state(0, [("trigger", "register")]), state(1, observations=[
                {"kind": "became_true", "target": 'recorded("case")'},
                {"kind": "state_violation", "violation_kind": "duty", "target": 'log("case")'}])]},
            "product": [[0, 0], [1, 0], [2, 1]]}]}]}


def run(handler, *, project_id="p", standalone=False):
    inputs = {"physical": {"language": "eflint", "source": NORMS}} if standalone else {
        "physical": {"language": "petri-net", "source": PROCESS_PN},
        "normative": {"language": "eflint", "source": NORMS}, "qualification": RULES}
    return handler.handle(AgentRequest(intent="verify_eflint", project_id=project_id, payload={
        **inputs, "analysis": CHECKS, "options": {"verbose": True}}))


def ask(handler, result, *, project_id="p", **selection):
    return handler.handle(AgentRequest(intent="explain_counterexample", project_id=project_id,
        payload={"run_id": result.output["run_id"], **selection}))


def advice_provider(suggestions=None):
    return ScriptedLLMProvider({"counterexample_advice": {
        "explanation": "The process reaches done in this trace.",
        "suggestions": suggestions or []}})


SUGGESTION = {"target": "process", "change": "Review the finish transition's preconditions.",
              "physical_state": 1, "source_line": 5, "source_excerpt": "transition finish"}


def test_verbose_trace_is_lossless_and_legacy_witness_survives(tmp_path):
    raw = detailed_result()
    service = FakeService(raw)
    handler = make_handler(service, tmp_path)
    result = run(handler)
    prop = result.output["properties"][0]
    trace = prop["traces"][0]
    assert result.ok and result.output["verdict"] == "failed"
    assert service.submitted[0]["options"]["verbose"] is True
    assert prop["witness"] == [["begin"], ["finish"]]
    assert "begin →" not in result.output["summary"]  # Avoid repeating the diagram in prose.
    for key in ("physical", "normative", "product"):
        assert trace[key] == raw["results"][0]["traces"][0][key]
    assert trace["replay_eflint"] == NORMS + "\n\nregister.\n"
    saved = handler.load_run(result.artifacts_ref)
    assert saved["report"]["properties"][0] == prop
    assert saved["request"]["inputs"]["normative"]["source"] == NORMS


def test_initial_only_and_standalone_prefix_export():
    source = 'Fact flag Identified by String.\n+flag("initial").'
    raw = {"id": "p", "outcome": "counterexample", "bound": 0,
           "traces": [{"physical": {"states": [state(0)]}, "normative": None, "product": []}]}
    model = {"physical": {"language": "eflint", "source": source}}
    result = property_result(raw, model)
    assert result.traces[0].replay_eflint.strip() == source
    # Inputs include the fixed analysis start prefix, but never repeat model initialization.
    raw["traces"][0]["physical"]["states"] = [
        state(0, [("create", 'flag("prefix")'), ("obfuscate", 'flag("initial")')]),
        state(1, [("terminate", 'flag("prefix")')]), state(2)]
    result = property_result(raw, model)
    exported = result.traces[0].replay_eflint
    assert exported == source + '\n\n{\n    +flag("prefix").\n    ~flag("initial").\n}\n-flag("prefix").\n'
    assert exported.count('+flag("initial").') == 1


def test_multiple_steps_simultaneous_inputs_and_unpaired_tail():
    raw = detailed_result()["results"][0]
    trace = raw["traces"][0]
    trace["normative"]["states"] = [
        state(0, [("trigger", "first"), ("trigger", "second")]),
        state(1, [("create", 'recorded("case")')]),
        state(2, [("terminate", 'recorded("case")')]), state(3)]
    trace["product"][-1] = [2, 2]
    result = property_result(raw, {"normative": {"language": "eflint", "source": NORMS}})
    assert result.traces[0].product == [(0, 0), (1, 0), (2, 2)]
    assert result.traces[0].replay_eflint.endswith(
        '{\n    first.\n    second.\n}\n+recorded("case").\n-recorded("case").\n')
    assert len(result.traces[0].normative.states) == 4


def test_legacy_missing_and_malformed_traces_do_not_change_verdicts():
    legacy = property_result(CE["results"][0])
    assert legacy.witness == [["begin"], ["finish"]] and not legacy.traces
    assert not property_result({"outcome": "inconclusive"}).traces
    raw = detailed_result()["results"][0]
    raw["traces"][0]["product"][-1] = [2, 99]
    malformed = property_result(raw)
    assert malformed.outcome == "counterexample" and malformed.trace_error and not malformed.traces


@pytest.mark.parametrize("model", [
    {"language": "eflint", "source": '#require "norms.eflint".', "dependencies": {"norms.eflint": NORMS}},
    {"language": "petri-net", "source": PROCESS_PN},
])
def test_unsupported_exports_keep_the_diagram(model):
    result = property_result(detailed_result()["results"][0], {"normative": model})
    assert result.traces[0].replay_eflint is None
    assert result.traces[0].replay_unavailable and result.traces[0].product


def test_multiple_properties_and_traces_retain_order(tmp_path):
    raw = detailed_result()
    raw["results"][0]["traces"] *= 2
    raw["results"].insert(0, {"id": "ok", "outcome": "no_counterexample_within_bound", "traces": []})
    result = run(make_handler(FakeService(raw), tmp_path))
    assert [p["id"] for p in result.output["properties"]] == ["ok", "never-finish"]
    assert len(result.output["properties"][1]["traces"]) == 2


def test_advice_is_deferred_cached_and_uses_checked_sources(tmp_path):
    handler = make_handler(FakeService(detailed_result()), tmp_path)
    provider = advice_provider([SUGGESTION])
    handler._provider = provider
    result = run(handler)
    assert not provider.calls
    reply = ask(handler, result)
    assert reply.ok and reply.output["status"] == "available"
    assert reply.output["suggestions"][0] == SUGGESTION
    prompt = json.loads(provider.calls[0].prompt)
    assert prompt["inputs"]["physical"]["source"] == PROCESS_PN
    assert "replay_eflint" not in prompt["trace"]
    # Cache also survives a new handler / process.
    other = EflintVerifierHandler(runs_dir=tmp_path / "verifier_runs", provider=advice_provider())
    assert ask(other, result).output == reply.output
    assert not other._provider.calls
    assert result.output["verdict"] == "failed"


@pytest.mark.parametrize("selection", [{"property_index": 9}, {"trace_index": 9}, {"trace_index": -1}])
def test_bad_selections_do_not_call_provider(tmp_path, selection):
    handler = make_handler(FakeService(detailed_result()), tmp_path)
    handler._provider = advice_provider()
    result = run(handler)
    assert not ask(handler, result, **selection).ok
    assert not handler._provider.calls


def test_wrong_project_is_refused(tmp_path):
    handler = make_handler(FakeService(detailed_result()), tmp_path)
    handler._provider = advice_provider()
    assert not ask(handler, run(handler), project_id="another").ok
    assert not handler._provider.calls


@pytest.mark.parametrize("suggestion", [
    {**SUGGESTION, "target": "eflint"},
    {**SUGGESTION, "target": "property"},
    {**SUGGESTION, "source_excerpt": "invented"},
    {**SUGGESTION, "physical_state": 99},
])
def test_invalid_or_ungrounded_advice_is_unavailable(tmp_path, suggestion):
    handler = make_handler(FakeService(detailed_result()), tmp_path)
    handler._provider = advice_provider([suggestion])
    result = run(handler)
    assert ask(handler, result).output["status"] == "unavailable"
    assert result.ok and result.output["properties"][0]["traces"][0]["replay_eflint"]


def test_standalone_explanation_only_and_provider_failure(tmp_path):
    raw = detailed_result()
    trace = raw["results"][0]["traces"][0]
    trace.update(physical=trace["normative"], normative=None, product=[])
    handler = make_handler(FakeService(raw), tmp_path)
    handler._provider = advice_provider([SUGGESTION])
    result = run(handler, standalone=True)
    assert ask(handler, result).output["status"] == "unavailable"
    handler._provider = ScriptedLLMProvider()  # no response registered: provider failure
    assert ask(handler, result).output["status"] == "unavailable"
    handler._provider = advice_provider()
    answer = ask(handler, result)
    assert answer.output["status"] == "available" and answer.output["suggestions"] == []


def test_large_prompt_is_not_silently_truncated(tmp_path, monkeypatch):
    handler = make_handler(FakeService(detailed_result()), tmp_path)
    handler._provider = advice_provider()
    result = run(handler)
    monkeypatch.setenv("EFLINT_ADVICE_MAX_INPUT_CHARS", "1")
    assert "too large" in ask(handler, result).output["message"]
    assert not handler._provider.calls
