"""Opt-in Rust checks: EFLINT_PROPERTIES_LIVE=1 uses HTTP; EFLINT_PROPERTIES_WORKER
can instead name an existing webservice binary to exercise its engine without a server.
"""
import copy
import json
import os
import subprocess
import tempfile

import pytest

from agents.contract import AgentRequest
from agents.eflint_property_author.agent import EflintPropertyAuthor
from agents.eflint_verifier.agent import EflintVerifierHandler
from agents.eflint_verifier.client import JobOutcome
from agents.eflint_verifier.config import VerifierSettings
from agents.text_to_bpmn.pipeline.llm.mock import ScriptedLLMProvider

pytestmark = pytest.mark.skipif(not (os.getenv('EFLINT_PROPERTIES_LIVE') or os.getenv('EFLINT_PROPERTIES_WORKER')),
                               reason='Opt-in real eFLINT service/worker integration')


class WorkerClient:
    settings = VerifierSettings()

    def run(self, body):
        with tempfile.TemporaryDirectory(prefix='property-test-') as directory:
            result = subprocess.run([os.environ['EFLINT_PROPERTIES_WORKER'], '--worker'],
                input=json.dumps(body), text=True, capture_output=True, cwd=directory, timeout=30, check=True)
            output = json.loads(result.stdout)
            return JobOutcome('worker', 'succeeded' if output['status'] == 'success' else 'failed',
                              output.get('result'), output.get('error'), 0)


@pytest.fixture
def verifier(tmp_path):
    return EflintVerifierHandler(client=WorkerClient() if os.getenv('EFLINT_PROPERTIES_WORKER') else None,
                                 runs_dir=tmp_path / 'verification')


def check(verifier, source, analysis, bound=1, operation='model-check', dependencies=None):
    return verifier.handle(AgentRequest(intent='verify_eflint', payload={
        'operation': operation, **({'target': 'model-check'} if operation == 'validate' else {}),
        'physical': {'language': 'eflint', 'source': source, 'dependencies': dependencies or {}},
        'analysis': analysis, 'options': {'max_states': bound}}))


@pytest.mark.parametrize('formula,expected', [
    ('Globally (Holds flag("set"))', 'no_counterexample_within_bound'),
    ('Globally (Not (Holds flag("set")))', 'counterexample'),
    ('Next (Holds flag("set"))', 'counterexample'),
    ('Eventually (Holds flag("absent"))', 'counterexample'),
])
def test_finite_trace_and_initial_state(verifier, formula, expected):
    result = check(verifier, 'Fact flag Identified by String.\n+flag("set").',
                   f'Property sample Where {formula} And Open Facts = None.', bound=0)
    assert result.ok, result.error
    assert result.output['properties'][0]['outcome'] == expected


def test_action_counterexample_and_imports(verifier):
    source = 'Fact recorded Identified by String.\nEvent register Holds when True Creates recorded("case").\n'
    analysis = 'Property unrecorded Where Globally (Not (Holds recorded("case"))) And Open Facts = None.'
    result = check(verifier, source, analysis)
    assert result.ok, result.error
    assert result.output['properties'][0]['outcome'] == 'counterexample'
    assert result.output['properties'][0]['witness']
    imported = check(verifier, '#require "model.eflint".', analysis, dependencies={'model.eflint': source})
    assert imported.ok and imported.output['verdict'] == 'failed', imported.error
    missing = check(verifier, '#require "missing.eflint".', analysis, operation='validate')
    assert not missing.ok
    unknown = check(verifier, source, 'Property sample Where Holds unknown.', operation='validate')
    assert not unknown.ok


def test_generated_document_validates_and_checks(verifier, tmp_path):
    atom = {'name': 'flag', 'arguments': [{'kind': 'string', 'value': 'set'}]}
    draft = {'properties': [{'id': 'stays-set', 'requirement': 'Flag stays set',
        'interpretation': 'Flag holds throughout the finite execution.',
        'formula': {'op': 'Globally', 'operands': [{'op': 'Holds', 'atom': atom}]}}], 'questions': []}
    source = 'Fact flag Identified by String.\n+flag("set").'
    provider = ScriptedLLMProvider({'eflint_property_draft': copy.deepcopy(draft)})
    author = EflintPropertyAuthor(provider, verifier, tmp_path / 'proposals')
    proposal = author.handle(AgentRequest(intent='propose_eflint_properties', project_id='p', payload={
        'inputs': {'model': {'language': 'eflint', 'source': source}, 'requirements': 'Flag stays set'}}))
    assert proposal.ok and proposal.output['validation']['valid'], proposal.model_dump()
    result = check(verifier, source, proposal.output['ltl'])
    assert result.ok and result.output['verdict'] == 'passed', result.error


def test_singleton_literals_in_legacy_drafts_validate_and_check(verifier, tmp_path):
    atom = {'name': 'manager', 'arguments': [{'kind': 'constructor', 'value': 'Manager', 'arguments': []}]}
    draft = {'properties': [{'id': 'manager-remains', 'requirement': 'Manager remains present',
        'interpretation': 'The singleton manager holds throughout the execution.',
        'formula': {'op': 'Globally', 'operands': [{'op': 'Holds', 'atom': atom}]}}], 'questions': []}
    source = 'Fact manager Identified by Manager.\n+manager(Manager).'
    author = EflintPropertyAuthor(ScriptedLLMProvider({'eflint_property_draft': draft}), verifier, tmp_path / 'proposals')
    proposal = author.handle(AgentRequest(intent='propose_eflint_properties', project_id='p', payload={
        'inputs': {'model': {'language': 'eflint', 'source': source}, 'requirements': 'Manager remains present'}}))
    assert proposal.ok and proposal.output['validation']['valid'], proposal.model_dump()
    assert 'manager("Manager")' in proposal.output['ltl']
    result = check(verifier, source, proposal.output['ltl'])
    assert result.ok and result.output['verdict'] == 'passed', result.error
