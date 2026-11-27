"""T2.4: the workbench records generated results, and lists verification runs that predate the
coordinator's freshness metadata (read through the verifier's contract, conservatively outdated)."""
import json

import pytest

from agents.contract import AgentHandler, AgentManifest, AgentResult, InProcessAgent
from agents.coordinator import handoff as H
from agents.coordinator.workbench import WorkbenchPatch
from tests.coordinator.test_generation_conflicts import Generator, act
from tests.eflint_property_author.test_properties import coordinator as build_coordinator
from tests.petri_net_generator._samples import MINIMAL as BPMN


@pytest.fixture
def setup(tmp_path):
    c, *_ = build_coordinator(tmp_path)
    gen = Generator()
    c.registry._agents['gen'] = InProcessAgent(gen)
    c.registry._intent_map.update(generate_eflint='gen', engineer_process='gen')
    c.patch_workbench('u', 'p', WorkbenchPatch(legal_text='v1', description='desc'))
    return c, gen


def test_applied_generation_is_recorded_as_activated(setup):
    c, _ = setup
    act(c, 'generate_eflint')
    data = c.workbench('u', 'p')
    record = data['generated']['eflint']
    assert record['source'] == 'Fact generated.' and record['run_id'] == 'run1'
    assert record['activated'] is True and record['error'] is None
    assert data['artifacts']['eflint']['origin'] == 'generated'


def test_translated_net_is_recorded_with_its_bpmn_origin(setup, monkeypatch):
    c, gen = setup
    c.registry._intent_map['generate_petri_net'] = 'gen'
    c.handoff.save_bpmn('p', BPMN)
    monkeypatch.setattr(gen, 'handle', lambda request: AgentResult(
        agent='gen', intent=request.intent, output={'pnml': '<pnml>net</pnml>', 'validation': {'soundness': 'passed'}},
        artifacts_ref='net1'))
    act(c, 'translate_bpmn')
    data = c.workbench('u', 'p')
    assert data['generated']['petri_net']['activated'] is True
    assert data['generated']['petri_net']['diagnostics'] == {'soundness': 'passed'}
    assert data['artifacts']['petri_net']['origin'] == 'generated from BPMN'


def test_failed_generation_is_recorded_without_activation(setup, monkeypatch):
    c, gen = setup
    spec = c.handoff.load('p', H.EFLINT)
    monkeypatch.setattr(gen, 'handle', lambda request: AgentResult(
        agent='gen', intent=request.intent, status='failed', error='provider down', output={}, artifacts_ref='run3'))
    act(c, 'generate_eflint')
    record = c.workbench('u', 'p')['generated']['eflint']
    assert record['activated'] is False and record['error'] == 'provider down' and record['source'] is None
    assert c.handoff.load('p', H.EFLINT) == spec


class LegacyVerifier(AgentHandler):
    """Serves saved verification runs the way the eFLINT verifier does (``show_verification``)."""
    reports = {
        'old1': {'operation': 'compliance-check', 'verdict': 'passed', 'summary': 'no violation', 'project_id': 'p'},
        'old2': {'operation': 'model-check', 'verdict': 'failed', 'summary': 'counterexample', 'project_id': 'p'},
        'val1': {'operation': 'validate', 'verdict': 'passed', 'summary': 'compiles', 'project_id': 'p'},
        'err1': {'operation': 'compliance-check', 'error': 'solver crashed', 'project_id': 'p'},
    }

    def manifest(self):
        return AgentManifest(name='eflint_verifier')

    def handle(self, request):
        report = self.reports.get(request.payload.get('run_id'))
        if request.intent != 'show_verification' or report is None:
            return AgentResult(agent='eflint_verifier', intent=request.intent, status='failed', error='not found')
        return AgentResult(agent='eflint_verifier', intent=request.intent,
                           output={'report': dict(report), 'request': {'operation': report['operation']}})


def test_verification_history_without_freshness_metadata(tmp_path):
    c, *_ = build_coordinator(tmp_path)
    c.registry._agents['eflint_verifier'] = InProcessAgent(LegacyVerifier())
    project = c.store.get('u', 'p')
    project.runs += ['old1', 'old2', 'val1', 'err1', 'missing', 'noresult']
    c.store.save(project)
    # A metadata file without a stored result (from an interrupted save) is completed from the agent.
    c.handoff.save('p', 'verification-noresult.json', json.dumps({'standalone': False, 'snapshot': 'x', 'outdated': False}))
    LegacyVerifier.reports['noresult'] = {'operation': 'compliance-check', 'verdict': 'passed', 'summary': 'ok', 'project_id': 'p'}
    try:
        rows = {row['run_id']: row for row in c.verification_runs('u', 'p')['runs']}
    finally:
        del LegacyVerifier.reports['noresult']
    assert set(rows) == {'old1', 'old2', 'err1', 'noresult'}  # validations and unknown runs are not listed
    assert all(row['outdated'] for row in rows.values())  # no freshness evidence: conservatively outdated
    assert rows['old1']['mode'] == 'compliance' and rows['old1']['verdict'] == 'passed'
    assert rows['old2']['mode'] == 'normative' and rows['old2']['verdict'] == 'failed'
    assert rows['err1']['verdict'] == 'error' and rows['err1']['summary'] == 'solver crashed'
    detail = c.verification_runs('u', 'p', 'old1')
    assert detail['agent_result']['output']['checked_inputs'] == {'operation': 'compliance-check'}
    with pytest.raises(KeyError):
        c.verification_runs('u', 'p', 'not-a-run')
