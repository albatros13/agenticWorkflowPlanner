"""Workbench integration: real coordinator / stores / author, deterministic agent providers."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import TypeAdapter

from agents.contract import AgentRequest, AgentResult, InProcessAgent, HttpAgent
from agents.contract.service import make_agent_app
from agents.coordinator import handoff as H
from agents.coordinator.workbench import WorkbenchAction, WorkbenchPatch
from agents.coordinator.artifacts import RevisionConflict
from tests.eflint_property_author.test_properties import coordinator as property_coordinator, MODEL
from tests.qualification_proposer.test_proposals import coordinator as qualification_coordinator
from tests.eflint_verifier._fake_service import make_handler, FakeService, NORMS, PROCESS_PN, RULES, CE

LTL = '// exact uploaded source\nProperty flag Where (Globally (Holds flag("set"))).\n\n'


def action(c, name, **params):
    return c.typed_action('u', 'p', TypeAdapter(WorkbenchAction).validate_python({'action': name, **params}))


@pytest.fixture
def setup(tmp_path):
    c, author, verifier, calls = property_coordinator(tmp_path)
    class NeverClassify:
        def classify(self, *a, **kw):
            raise AssertionError('Workbench buttons must bypass classification')
    c.classifier = NeverClassify()
    return c, author, verifier, calls


def test_source_and_draft_persistence_conflict_and_old_project_defaults(setup):
    c, _, verifier, calls = setup
    before = c.handoff.snapshot('p')
    data = c.workbench('u', 'p')
    assert data['project']['legal_text'] == ''
    c.patch_workbench('u', 'p', WorkbenchPatch(legal_text='A rule.', drafts={
        'eflint': {'source': 'unsaved draft', 'base_revision': data['revisions']['eflint']}}))
    reopened = c.workbench('u', 'p')
    assert reopened['project']['legal_text'] == 'A rule.'
    assert reopened['drafts']['eflint']['source'] == 'unsaved draft'
    assert c.handoff.snapshot('p') == before
    assert not calls and not verifier.calls
    assert not c.import_artifact('u', 'p', 'eflint', 'Fact changed.', data['revisions']['eflint']).needs_input
    with pytest.raises(RevisionConflict):
        c.import_artifact('u', 'p', 'eflint', 'Fact overwritten.', data['revisions']['eflint'])
    with pytest.raises(RevisionConflict):
        action(c, 'generate_properties', requirements='Always true', expected_revisions={'eflint': data['revisions']['eflint']})
    assert c.workbench('u', 'p')['drafts']['eflint']['source'] == 'unsaved draft'


def test_manual_ltl_activation_is_separate_exact_and_bound_zero(setup):
    c, author, verifier, calls = setup
    prepared = action(c, 'prepare_properties', source=LTL, options={'max_states':0})
    proposal = prepared.agent_result.output
    assert proposal['source_kind'] == 'manual' and proposal['ltl'] == LTL
    assert verifier.calls[-1].payload['operation'] == 'validate'
    assert verifier.calls[-1].payload['target'] == 'model-check'
    assert not calls and c.handoff.load('p', H.PROPERTIES_LTL) is None
    saved = action(c, 'activate_properties', proposal_id=proposal['id'])
    assert not saved.needs_input, saved.reply
    assert c.handoff.load('p', H.PROPERTIES_LTL) == LTL
    assert all(r.payload['operation'] == 'validate' for r in verifier.calls)
    checked = action(c, 'check_properties')
    assert not checked.needs_input, checked.reply
    assert verifier.calls[-1].payload['analysis'] == LTL
    assert verifier.calls[-1].payload['options']['max_states'] == 0
    assert not calls
    assert c.store.get('u','p').state == 'VERIFIED'
    assert c.workbench('u','p')['readiness']['normative_verification']


def test_failed_compilation_and_revalidation_after_spec_edit(setup):
    c, _, verifier, calls = setup
    verifier.valid = False
    p = action(c, 'prepare_properties', source=LTL).agent_result.output
    assert action(c, 'activate_properties', proposal_id=p['id']).needs_input
    assert action(c, 'check_properties').needs_input
    assert all(r.payload['operation'] == 'validate' for r in verifier.calls)
    c.import_artifact('u','p','eflint',MODEL['source'] + '\nFact more.')
    verifier.valid = True
    renewed = action(c, 'prepare_properties', source=LTL, proposal_id=p['id']).agent_result.output
    assert renewed['id'] != p['id'] and renewed['parent_id'] == p['id']
    assert renewed['ltl'] == LTL and renewed['model_fingerprint'] != p['model_fingerprint']
    assert not action(c, 'activate_properties', proposal_id=renewed['id']).needs_input
    assert not calls


def test_generated_to_manual_revision_preserves_provenance(setup):
    c, _, verifier, calls = setup
    generated = action(c, 'generate_properties', requirements='Flag stays set').agent_result.output
    manual = action(c, 'prepare_properties', source=LTL, proposal_id=generated['id']).agent_result.output
    assert manual['provenance_id'] == generated['id']
    assert manual['draft'] is None and manual['source_kind'] == 'manual'
    assert len(calls) == 1


def test_dialog_restores_uses_saved_context_and_accepts_without_checking(tmp_path):
    c, h, verifier = qualification_coordinator(tmp_path)
    c.patch_workbench('u','p',WorkbenchPatch(legal_text='Completion must register the case.'))
    started = action(c,'qualification',command='start')
    assert started.agent_result.ok, started.reply
    assert started.agent_result.output['inputs']['regulatory_text'] == 'Completion must register the case.'
    assert len(c.workbench('u','p')['conversation']['transcript']) == 2
    action(c,'qualification',command='pause')
    assert c.workbench('u','p')['project']['qualification_conversation']['status'] == 'paused'
    action(c,'qualification',command='resume')
    result = action(c,'qualification',command='answer',message='Yes, finish registers the case.')
    pid = result.agent_result.output['proposal_id']
    accepted = action(c,'qualification',command='accept',proposal_id=pid)
    assert not accepted.needs_input, accepted.reply
    assert h.load('p',H.QUALIFICATION)
    assert all(r.payload['operation'] == 'validate' for r in verifier.calls)
    c.patch_workbench('u','p',WorkbenchPatch(legal_text='Different rules'))
    assert c.workbench('u','p')['conversation']['outdated']
    assert not c.workbench('u','p')['readiness']['compliance_verification']


def test_compliance_is_explicit_and_history_freshness_is_scoped(tmp_path):
    c, _, _, _ = property_coordinator(tmp_path)
    service = FakeService()
    verifier = make_handler(service,tmp_path)
    c.registry._agents['eflint_verifier'] = InProcessAgent(verifier)
    h=c.handoff
    for name,source in [(H.EFLINT,NORMS),(H.PETRI_NET_TEXT,PROCESS_PN),(H.QUALIFICATION,RULES),(H.ANALYSIS,'Property unwanted Where True.')]: h.save('p',name,source)
    response=action(c,'check_compliance',max_states=0)
    assert response.agent_result.ok, response.reply
    sent=service.submitted[-1]
    assert sent['operation']=='compliance-check' and 'unwanted' not in sent['inputs']['analysis']
    assert sent['options']['max_states']==0
    rid=response.agent_result.artifacts_ref
    assert c.verification_runs('u','p')['runs'][0]['run_id']==rid
    assert not c.verification_runs('u','p',rid)['outdated']
    h.save('p',H.PROPERTIES_LTL,LTL)
    assert not c.verification_runs('u','p',rid)['outdated']
    c.import_artifact('u','p','petri_net',PROCESS_PN+'\nplace extra')
    assert c.verification_runs('u','p',rid)['outdated']
    with pytest.raises(KeyError): c.verification_runs('other','p',rid)


@pytest.mark.parametrize('outcome', ['passed','counterexample','inconclusive','error'])
def test_all_verification_outcomes_can_reopen(tmp_path,outcome):
    c,_,_,_=property_coordinator(tmp_path)
    service=FakeService(CE if outcome=='counterexample' else {'results':[{'id':'test','outcome':'inconclusive'}]} if outcome=='inconclusive' else None,
                        fail={'code':'unavailable','message':'Unavailable'} if outcome=='error' else None)
    c.registry._agents['eflint_verifier']=InProcessAgent(make_handler(service,tmp_path))
    for name,source in [(H.PETRI_NET_TEXT,PROCESS_PN),(H.QUALIFICATION,RULES)]: c.handoff.save('p',name,source)
    response=action(c,'check_compliance')
    rid=response.agent_result.artifacts_ref
    saved=c.verification_runs('u','p',rid)
    assert saved['agent_result']['output']==response.agent_result.output
    assert not saved['outdated']


def test_http_endpoints_ownership_revision_errors_and_shell(setup,monkeypatch):
    import agents.coordinator.service as svc
    c,*_=setup;monkeypatch.setattr(svc,'_coordinator',c)
    with TestClient(svc.app) as client:
        assert client.get('/workbench').status_code==200
        assert client.get('/').status_code==200
        assert client.get('/static/workbench/app.js').status_code==200
        root='/coordinator/projects/p'
        assert client.get(root+'/workbench?user_id=other').status_code==404
        assert client.get(root+'/artifacts/eflint?user_id=other').status_code==404
        assert client.post(root+'/petri-net-preview?user_id=other',json={}).status_code==404
        assert client.get(root+'/verification?user_id=other').status_code==404
        assert client.get(root+'/verification/not-owned?user_id=u').status_code==404
        assert client.get(root+'/artifacts/secret?user_id=u').status_code==422
        assert client.post(root+'/actions?user_id=u',json={'action':'execute','text':'anything'}).status_code==422
        assert client.post(root+'/artifacts?user_id=u',json={'kind':'eflint','source':'Fact extra.','expected_revision':'wrong'}).status_code==409
        created=client.post('/coordinator/projects?user_id=u',json={'name':'Normative first'}).json()
        assert c.store.get('u',created['project']['id']).description==''
        prepared=client.post(root+'/actions?user_id=u',json={'action':'prepare_properties','source':LTL,'options':{'max_states':0}})
        assert prepared.status_code==200, prepared.text
        pid=prepared.json()['agent_result']['artifacts_ref']
        assert client.post(root+'/actions?user_id=other',json={'action':'activate_properties','proposal_id':pid}).status_code==404


def test_verifier_and_preview_capabilities_work_over_http_contract(tmp_path):
    from agents.petri_net_generator.agent import PetriNetGeneratorHandler
    from tests.test_project_artifacts import PNML
    from tests.eflint_verifier.test_agent import COMPOSITION
    verifier=make_handler(FakeService(),tmp_path)
    with TestClient(make_agent_app('Verifier',lambda:verifier)) as client:
        remote=HttpAgent('eflint_verifier','http://testserver')
        remote._client=lambda: client
        run=remote.invoke(AgentRequest(intent='verify_eflint',project_id='p',payload=COMPOSITION))
        shown=remote.invoke(AgentRequest(intent='show_verification',project_id='p',payload={'run_id':run.artifacts_ref}))
        assert shown.ok and shown.output['request']['operation']=='compliance-check'
        assert not remote.invoke(AgentRequest(intent='show_verification',project_id='other',payload={'run_id':run.artifacts_ref})).ok
        assert remote.invoke(AgentRequest(intent='list_verification',project_id='other')).output['runs']==[]
    handler=PetriNetGeneratorHandler(runs_dir=tmp_path/'nets')
    with TestClient(make_agent_app('Petri net',lambda:handler)) as client:
        remote=HttpAgent('petri_net_generator','http://testserver');remote._client=lambda:client
        preview=remote.invoke(AgentRequest(intent='preview_petri_net',project_id='p',payload={'source':PNML}))
        assert preview.ok and preview.output['dot'].startswith('digraph')
        assert not (tmp_path/'nets').exists()
