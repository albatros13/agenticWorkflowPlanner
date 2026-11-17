"""Opt-in replay checks against the real Rust engine, without HTTP or LLM calls."""
import copy
import json
import os
import subprocess
import tempfile

import pytest

from agents.eflint_verifier.traces import property_result
from ._fake_service import PROCESS_PN

WORKER = os.getenv("EFLINT_COUNTEREXAMPLES_WORKER") or os.getenv("EFLINT_PROPERTIES_WORKER")
pytestmark = pytest.mark.skipif(not WORKER, reason="Set EFLINT_COUNTEREXAMPLES_WORKER to the Rust webservice binary")


def execute(body):
    with tempfile.TemporaryDirectory(prefix="counterexample-replay-") as directory:
        proc = subprocess.run([WORKER, "--worker"], input=json.dumps(body), text=True,
                              capture_output=True, cwd=directory, timeout=30, check=True)
        result = json.loads(proc.stdout)
        assert result["status"] == "success", result
        return result["result"]["results"][0]


def state_facts(state):
    return sorted(json.dumps(o, sort_keys=True) for o in state["observations"]
                  if o["kind"] in ("holds", "numeric", "state_violation"))


def assert_every_prefix_replays(model, native):
    for last, expected in enumerate(native["states"]):
        prefix = copy.deepcopy(native)
        prefix["states"] = prefix["states"][:last + 1]
        prefix["states"][-1]["labels"] = []
        raw = {"id": "replay", "outcome": "counterexample", "traces": [
            {"physical": prefix, "normative": None, "product": []}]}
        trace = property_result(raw, {"physical": model}).traces[0]
        assert trace.replay_eflint, trace.replay_unavailable
        replayed = execute({"operation": "run", "inputs": {"physical": {
            "language": "eflint", "source": trace.replay_eflint}}, "options": {"verbose": True}})
        assert replayed["outcome"] == "execution"
        final = replayed["traces"][0]["physical"]["states"][-1]
        assert state_facts(final) == state_facts(expected), trace.replay_eflint


def test_product_replay_preserves_simultaneous_outputs_and_temporary_violations():
    source = '''Fact flag Identified by String.
+actor("alice").
+flag("seed").
Duty watch Holder actor Claimant actor2 Violated when flag("x").
+watch("alice", "alice").
Event raise Holds when True Creates flag("x").
Event stamp Holds when True Creates flag("y").
Act lower Actor actor Conditioned by flag("missing") Terminates flag("x").
'''
    model = {"language": "eflint", "source": source}
    inputs = {"physical": {"language": "petri-net", "format": "pn", "source": PROCESS_PN},
              "normative": model,
              "qualification": 'Sequence\nfinish\nQualify as\nraise, lower("alice").\n\n'
                               'Sequence\nfinish\nQualify as\nstamp.\n',
              "analysis": "Compliance-checking With Physical Actions = begin, finish."}
    raw = execute({"operation": "compliance-check", "inputs": inputs,
                   "options": {"max_states": 2, "verbose": True}})
    assert raw["outcome"] == "counterexample"
    trace = property_result(raw, inputs).traces[0]
    assert trace.product == [(0, 0), (1, 0), (2, 2)]
    assert len(trace.normative.states[0].labels) == 2
    kinds = {o.kind for o in trace.normative.states[1].observations}
    assert {"state_violation", "transition_violation"} <= kinds
    assert not any(o.kind == "state_violation" for o in trace.normative.states[2].observations)
    assert "{\n    raise.\n    stamp.\n}" in trace.replay_eflint
    assert_every_prefix_replays(model, raw["traces"][0]["normative"])


@pytest.mark.parametrize("start", ["", ' And Start Configuration = +flag("prefix"), -flag("initial")'])
def test_standalone_initialization_and_start_configuration(start):
    model = {"language": "eflint", "source": 'Fact flag Identified by String.\n+flag("initial").'}
    analysis = 'Property absent Where Holds flag("missing") And Open Facts = None' + start + '.'
    raw = execute({"operation": "model-check", "inputs": {"physical": model, "analysis": analysis},
                   "options": {"max_states": 0, "verbose": True}})
    assert raw["outcome"] == "counterexample"
    trace = property_result(raw, {"physical": model}).traces[0]
    assert trace.replay_eflint.count('+flag("initial").') == 1
    if start:
        assert '+flag("prefix").' in trace.replay_eflint
        assert '-flag("initial").' in trace.replay_eflint
    else:
        assert len(trace.physical.states) == 1
    assert_every_prefix_replays(model, raw["traces"][0]["physical"])
