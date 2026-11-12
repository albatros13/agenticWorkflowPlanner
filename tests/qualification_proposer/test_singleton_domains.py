"""Named singleton domains retain constant arguments in qualification proposals."""
import os

import pytest

from agents.contract import AgentRequest, AgentResult
from agents.eflint_verifier.agent import EflintVerifierHandler
from agents.qualification_proposer.agent import QualificationProposer
from agents.text_to_bpmn.pipeline.llm.mock import ScriptedLLMProvider
from agents.text_to_eflint.generation import parse_base_spec
from agents.text_to_eflint.generation.render import render_single


SOURCE = '''
Fact employee Identified by Employee.
Fact employer Identified by Employer.
Fact request Identified by employer * employee.
Fact submitted Identified by request.
Act submit Actor employee Related to request Creates submitted(request).
+employee(Employee).
+employer(Employer).
+request(Employer, Employee).
'''
INPUTS = {
    "physical": {"language": "petri-net", "format": "pn",
                 "source": "place ready = 1\nplace done\ntransition finish: ready -> done\n"},
    "normative": {"language": "eflint", "source": render_single(parse_base_spec(SOURCE))},
    "context": "Finishing submits the request on behalf of the employee.",
}
DRAFT = {
    "rules": [{"sequence": ["finish"], "outputs": [{"operation": "trigger", "atom": {
        "name": "submit", "arguments": [
            {"kind": "string", "value": "Employee"},
            {"kind": "constructor", "value": "request", "arguments": [
                {"kind": "string", "value": "Employer"}, {"kind": "string", "value": "Employee"},
            ]},
        ],
    }}], "rationale": "Finishing submits this employee's request."}],
    "coverage": [{"transition": "finish", "disposition": "used", "reason": "Submits the request."}],
    "questions": [],
}


def propose(tmp_path, verifier):
    provider = ScriptedLLMProvider({"qualification_draft": DRAFT})
    agent = QualificationProposer(provider, verifier, tmp_path / "proposals")
    result = agent.handle(AgentRequest(intent="propose_qualification", project_id="singleton-test", payload={"inputs": INPUTS}))
    assert result.ok, result.error
    assert result.output["validation"]["valid"], result.output["validation"]
    assert 'submit("Employee", request("Employer", "Employee"))' in result.output["rules_qr"]
    assert "Fact employee Identified by Employee." in provider.calls[0].prompt
    assert '"kind":"string","value":"Employee"' in provider.calls[0].system
    return result


def test_proposal_uses_quoted_constants_for_singleton_roles(tmp_path):
    class Verifier:
        def handle(self, request):
            assert request.payload["normative"]["source"] == INPUTS["normative"]["source"]
            assert 'submit("Employee", request("Employer", "Employee"))' in request.payload["qualification"]
            return AgentResult(agent="eflint_verifier", intent=request.intent, output={"verdict": "passed"})

    propose(tmp_path, Verifier())


@pytest.mark.skipif(not os.getenv("QUALIFICATION_LIVE"), reason="Opt-in local Rust integration")
def test_singleton_proposal_executes_against_rust_service(tmp_path):
    verifier = EflintVerifierHandler(runs_dir=tmp_path / "verification")
    proposal = propose(tmp_path, verifier)
    result = verifier.handle(AgentRequest(intent="verify_eflint", payload={
        "operation": "model-check", "physical": INPUTS["physical"], "normative": INPUTS["normative"],
        "qualification": proposal.output["rules_qr"],
        "analysis": ('Property submitted Where Globally ((Tokens done = 1) Implies '
                     '(Holds submitted(request("Employer", "Employee")))).'),
        "options": {"max_states": 2, "timeout_seconds": 15},
    }))
    assert result.ok, result.error
    assert result.output["verdict"] == "passed", result.output
    assert result.output["properties"][0]["outcome"] == "no_counterexample_within_bound"
