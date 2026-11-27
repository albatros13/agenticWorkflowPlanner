import copy
import json
import pytest
from agents.contract import AgentManifest, AgentRequest, AgentResult, AgentRegistry, InProcessAgent
from agents.qualification_proposer.agent import QualificationProposer, Draft, render, INTENTS
from agents.text_to_bpmn.pipeline.llm.mock import ScriptedLLMProvider
from agents.coordinator.coordinator import Coordinator
from agents.coordinator.projects.json_store import JsonProjectStore
from agents.coordinator.projects.models import Project
from agents.coordinator.handoff import ModelHandoff
from agents.coordinator.state.machine import StateMachine
from pathlib import Path

INPUTS={'physical':{'language':'petri-net','format':'pn','source':'place ready = 1\nplace done\ntransition finish: ready -> done\n','dependencies':{}},
        'normative':{'language':'eflint','format':None,'source':'Event register Holds when True.','dependencies':{}},'context':'test','regulatory_text':''}
DRAFT={'rules':[{'sequence':['finish'],'outputs':[{'operation':'trigger','atom':{'name':'register'}}],'rationale':'Finish registers the case.'}],
       'questions':[], 'coverage':[{'transition':'finish','disposition':'used','reason':'Registers completion'}]}


def question(text='Does finish mean that the case is registered?', decisions=None, deferred=None):
    return dict(phase='questioning', reply='Let’s clarify the intended mapping.', question=text,
                decisions=decisions or [], deferred_mappings=deferred or [])


def review_turn(draft=None):
    draft = copy.deepcopy(draft or DRAFT)
    return dict(phase='review', reply='The completion mapping is settled.',
                review='Finishing the task triggers registration of the case.', draft=draft,
                decisions=[dict(topic='finish', meaning='Completion registers the case', evidence='User confirmed it')],
                deferred_mappings=[dict(transitions=[c['transition']], reason=c['reason'])
                                   for c in draft['coverage'] if c['disposition'] == 'unresolved'])


class Verifier:
    def __init__(self): self.calls=[]; self.valid=True
    def manifest(self):
        return AgentManifest(name='eflint_verifier', version='test', description='Test verifier', capabilities=[])
    def handle(self,request):
        self.calls.append(request)
        return AgentResult(agent='eflint_verifier',intent=request.intent,output={'verdict':'passed' if self.valid else 'failed'},error=None if self.valid else 'bad names')

def setup(tmp_path,draft=None):
    provider=ScriptedLLMProvider({'qualification_draft':[copy.deepcopy(draft or DRAFT),copy.deepcopy(DRAFT)]})
    verifier=Verifier()
    return QualificationProposer(provider,verifier,tmp_path/'runs'),provider,verifier

def propose(agent,inputs=None):
    return agent.handle(AgentRequest(intent='propose_qualification',project_id='p',payload={'inputs':inputs or INPUTS}))

def test_draft_validate_repair_are_immutable(tmp_path):
    agent,provider,verifier=setup(tmp_path)
    first=propose(agent)
    assert first.ok,first.error
    assert first.output['validation']['valid']
    assert 'register.' in first.output['rules_qr']
    assert verifier.calls[0].payload['operation']=='validate'
    before=(tmp_path/'runs'/first.artifacts_ref/'proposal.json').read_text()
    repaired=agent.handle(AgentRequest(intent='repair_qualification',project_id='p',payload={'proposal_id':first.artifacts_ref,'inputs':INPUTS,'feedback':'Use the same completion event'}))
    assert repaired.ok,repaired.error
    assert repaired.artifacts_ref!=first.artifacts_ref
    assert (tmp_path/'runs'/first.artifacts_ref/'proposal.json').read_text()==before
    validation=agent.handle(AgentRequest(intent='validate_qualification',project_id='p',payload={'proposal_id':first.artifacts_ref}))
    assert validation.ok

def test_size_missing_and_wrong_owner(tmp_path,monkeypatch):
    agent,_,verifier=setup(tmp_path)
    monkeypatch.setenv('QUALIFICATION_MAX_INPUT_CHARS','1')
    assert not propose(agent).ok
    assert not verifier.calls
    monkeypatch.delenv('QUALIFICATION_MAX_INPUT_CHARS')
    proposal=propose(agent)
    assert proposal.ok
    result=agent.handle(AgentRequest(intent='show_qualification',project_id='other',payload={'proposal_id':proposal.artifacts_ref}))
    assert not result.ok
    assert not agent.handle(AgentRequest(intent='propose_qualification',project_id='p',payload={})).ok

def coordinator(tmp_path,draft=None):
    agent,provider,verifier=setup(tmp_path,draft)
    provider.register('qualification_conversation', [question(), review_turn(draft or DRAFT)])
    class NeverClassify:
        def classify(self,*args,**kwargs): raise AssertionError('Explicit commands must not call AI routing')
    wrapped=InProcessAgent(agent)
    registry=AgentRegistry({'qualification_proposer':wrapped},{i:'qualification_proposer' for i in INTENTS},{})
    store=JsonProjectStore(tmp_path/'projects')
    project=Project(id='p',user_id='u',name='UWV',description='test',state='VERIFIED')
    store.create(project)
    handoff=ModelHandoff(tmp_path/'handoff')
    handoff.save('p','model.pn',INPUTS['physical']['source']);handoff.save('p','spec.eflint',INPUTS['normative']['source'])
    c=Coordinator(registry=registry,store=store,handoff=handoff,classifier=NeverClassify(),machine=StateMachine.from_config(Path('config/project-states.json')))
    return c,handoff,verifier


def review(c):
    """Finish the default guided exchange, then inspect its immutable proposal."""
    first = c.handle_message('u', 'Propose qualification rules.', project_id='p')
    assert first.agent_result and first.agent_result.ok, first.reply
    result = c.handle_message('u', 'Finishing registers the case.', project_id='p')
    assert result.agent_result and result.agent_result.ok, result.reply
    proposal_id = result.agent_result.output['proposal_id']
    return c.handle_message('u', 'Show qualification proposal ' + proposal_id, project_id='p')

def test_chat_accept_stale_and_noop(tmp_path):
    c,h,v=coordinator(tmp_path)
    def chat(s): return c.handle_message('u',s,project_id='p')
    proposal=review(c)
    assert proposal.agent_result,proposal.reply
    pid=proposal.agent_result.artifacts_ref
    assert h.load('p','rules.qr') is None
    assert 'Qualification proposal' in chat('Show qualification proposal '+pid).reply
    v.valid=False
    assert 'Accepted qualification' not in chat('Accept qualification proposal '+pid).reply
    assert h.load('p','rules.qr') is None
    v.valid=True
    accepted=chat('Accept qualification proposal '+pid)
    assert accepted.state=='MODEL_READY_FOR_VERIFICATION',accepted.reply
    assert h.load('p','rules.qr')
    assert 'already active' in chat('Accept qualification proposal '+pid).reply
    h.save('p','spec.eflint','Event another Holds when True.')
    assert c.qualification._qualification_stale(c.store.get('u','p'))
    assert 'stale' in chat('Accept qualification proposal '+pid).reply

@pytest.mark.parametrize('unresolved', [False, True])
def test_questions_do_not_block_acceptance(tmp_path, unresolved):
    draft=copy.deepcopy(DRAFT);draft['questions']=['Does finishing count as registration?']
    if unresolved:
        draft['coverage'].append({'transition':'review','disposition':'unresolved','reason':'Needs interpretation'})
    c,h,v=coordinator(tmp_path,draft)
    if unresolved:
        h.save('p','model.pn',INPUTS['physical']['source']+'transition review: done -> done\n')
    proposal=review(c)
    p=proposal.agent_result.artifacts_ref
    assert 'Open questions do not block acceptance' in proposal.reply
    provider=c.registry.get('qualification_proposer')._handler.provider
    calls=len(provider.calls)
    reply=c.handle_message('u','Accept qualification proposal '+p,project_id='p')
    assert 'Accepted qualification proposal' in reply.reply
    assert reply.state=='MODEL_READY_FOR_VERIFICATION'
    assert h.load('p','rules.qr')==proposal.agent_result.output['rules_qr']
    assert len(provider.calls)==calls
    assert len(v.calls)==2  # Acceptance still revalidates the composition.
    assert json.loads(h.load('p','qualification-accepted.json'))['proposal_id']==p
    saved=c.handle_message('u','Show qualification proposal '+p,project_id='p')
    assert saved.agent_result.output['draft']['questions']==draft['questions']
    assert saved.agent_result.output['draft']['coverage']==draft['coverage']
    c=verification_coordinator(c,v)
    verified=c.handle_message('u','Verify against the eFLINT specification',project_id='p')
    assert verified.agent_result.ok,verified.reply
    assert v.calls[-1].payload['qualification']==proposal.agent_result.output['rules_qr']

@pytest.mark.parametrize('condition, expected', [
    ('invalid', 'bad names'),
    ('stale', 'stale'),
    ('retired', 'retired'),
    ('empty', 'No justified rules'),
])
def test_accept_with_questions_still_checks_composition_and_project(tmp_path, condition, expected):
    draft=copy.deepcopy(DRAFT)
    draft['questions']=['Does finishing count as registration?']
    if condition=='empty':
        draft['rules']=[]
        draft['coverage'][0]['disposition']='unresolved'
    c,h,v=coordinator(tmp_path,draft)
    proposal=review(c)
    if condition=='invalid':
        v.valid=False
    elif condition=='stale':
        h.save('p','spec.eflint','Event changed Holds when True.')
    elif condition=='retired':
        project=c.store.get('u','p')
        project.state='RETIRED'
        c.store.save(project)
    reply=c.handle_message('u','Accept qualification proposal '+proposal.agent_result.artifacts_ref,project_id='p')
    assert reply.needs_input and expected in reply.reply
    assert h.load('p','rules.qr') is None

def verification_coordinator(c, verifier):
    """Reopen persisted project data with both agents available."""
    from agents.coordinator.intent import HeuristicIntentClassifier
    registry = AgentRegistry(
        {'qualification_proposer': c.registry.get('qualification_proposer'),
         'eflint_verifier': InProcessAgent(verifier)},
        {**{i: 'qualification_proposer' for i in
            INTENTS},
         'verify_eflint': 'eflint_verifier'})
    return Coordinator(registry=registry, store=c.store, handoff=c.handoff,
                       machine=c.machine, classifier=HeuristicIntentClassifier())

def test_verification_recognizes_saved_proposal_then_reuses_accepted_rules(tmp_path):
    c, h, verifier = coordinator(tmp_path)
    proposal = review(c)
    pid = proposal.agent_result.artifacts_ref
    assert 'only after acceptance' in proposal.reply
    c = verification_coordinator(c, verifier)
    calls = len(verifier.calls)
    response = c.handle_message('u', 'Verify the model using the qualification rules', project_id='p')
    assert response.needs_input
    assert 'saved for this project' in response.reply
    assert 'Accept qualification proposal ' + pid in response.reply
    assert 'still need' not in response.reply
    assert len(verifier.calls) == calls
    assert h.load('p', 'rules.qr') is None
    accepted = c.handle_message('u', 'Accept qualification proposal ' + pid, project_id='p')
    assert 'Accepted qualification proposal' in accepted.reply
    for _ in range(2):
        response = c.handle_message('u', 'Verify against the eFLINT specification', project_id='p')
        assert response.agent_result.ok, response.reply
        assert verifier.calls[-1].payload['qualification'] == proposal.agent_result.output['rules_qr']

@pytest.mark.parametrize('condition, expected', [
    ('questions', 'Accept qualification proposal '),
    ('invalid', 'has not passed validation'),
    ('stale', 'It is stale'),
])
def test_verification_explains_why_proposal_is_pending(tmp_path, condition, expected):
    draft = copy.deepcopy(DRAFT)
    if condition == 'questions':
        draft['questions'] = ['Does finishing register the case?']
    c, h, verifier = coordinator(tmp_path, draft)
    if condition == 'invalid':
        verifier.valid = False
    review(c)
    if condition == 'stale':
        h.save('p', 'spec.eflint', 'Event changed Holds when True.')
    c = verification_coordinator(c, verifier)
    calls = len(verifier.calls)
    response = c.handle_message('u', 'Verify against the eFLINT specification', project_id='p')
    assert response.needs_input and expected in response.reply
    assert len(verifier.calls) == calls
    assert h.load('p', 'rules.qr') is None

def test_typed_render_and_bad_coverage(tmp_path):
    d=copy.deepcopy(DRAFT)
    d['rules'][0]['outputs']=[{'operation':op,'atom':{'name':'recorded','arguments':[{'kind':'constructor','value':'person','arguments':[{'kind':'string','value':'A "quoted" person'}]}]}} for op in ('create','terminate','obfuscate')]
    qr=render(Draft.model_validate(d))
    assert '+recorded(person(' in qr and '-recorded(' in qr and '~recorded(' in qr
    assert '\\"quoted\\"' in qr
    d['coverage']=[]
    a,_,_=setup(tmp_path,d)
    assert not propose(a).ok

def test_invalid_and_unavailable_validation_preserve_draft(tmp_path):
    agent,_,v=setup(tmp_path)
    v.valid=False
    p=propose(agent)
    assert p.ok and not p.output['validation']['valid']
    assert p.output['rules_qr']

def test_pnml_labels_and_graph(tmp_path):
    from agents.qualification_proposer.agent import inspect_physical
    from agents.eflint_verifier.schemas import ModelInput
    model=ModelInput(language='petri-net',source='''<pnml><net id="n"><page id="p"><place id="p0"><name><text>Ready place</text></name><initialMarking><text>1</text></initialMarking></place><place id="p1"><name><text>Done place</text></name></place><transition id="t"><name><text>Finish task</text></name></transition><arc id="a" source="p0" target="t"/><arc id="b" source="t" target="p1"/></page></net></pnml>''')
    graph,names,renamed=inspect_physical(model)
    assert names==['finish-task']
    assert graph['initial']=={'ready-place':1}
    assert graph['transitions'][0]['outputs']==[('done-place',1)]

@pytest.mark.skipif(not __import__('os').getenv('QUALIFICATION_LIVE'),reason='Opt-in local Rust integration')
def test_uwv_original_and_alternative_live(tmp_path):
    import json
    from agents.eflint_verifier.agent import EflintVerifierHandler
    from agents.eflint_verifier.config import VerifierSettings
    fixture=Path(__file__).parent/'fixtures'
    request=json.loads((fixture/'uwv.json').read_text())
    payload=dict(request['inputs'], operation='model-check',options={'max_states':20,'timeout_seconds':120})
    verifier=EflintVerifierHandler(settings=VerifierSettings.from_env(),runs_dir=tmp_path/'live')
    for expected,rules in [('passed',payload['qualification']),('failed',(fixture/'alternative.qr').read_text())]:
        payload['qualification']=rules
        result=verifier.handle(AgentRequest(intent='verify_eflint',payload=payload))
        assert result.ok,result.error
        assert result.output['verdict']==expected

def test_no_ai_for_validation_and_exactly_one_draft(tmp_path,monkeypatch):
    agent,provider,v=setup(tmp_path)
    calls=[]
    original=provider.generate_json
    def call(**kwargs):
        calls.append(kwargs)
        return original(**kwargs)
    monkeypatch.setattr(provider,'generate_json',call)
    p=propose(agent)
    assert p.ok
    assert len(calls)==1 and calls[0]['max_tokens']==8192
    agent.handle(AgentRequest(intent='validate_qualification',project_id='p',payload={'proposal_id':p.artifacts_ref}))
    assert len(calls)==1
    changed=copy.deepcopy(INPUTS);changed['context']='different'
    repair=agent.handle(AgentRequest(intent='repair_qualification',project_id='p',payload={'proposal_id':p.artifacts_ref,'inputs':changed}))
    assert not repair.ok and 'stale' in repair.error
    assert len(calls)==1

def test_service_exception_saved_and_empty_proposal(tmp_path):
    agent,_,v=setup(tmp_path)
    def unavailable(request): raise ConnectionError('service unreachable')
    v.handle=unavailable
    result=propose(agent)
    assert result.ok and not result.output['validation']['valid']
    assert result.output['rules_qr']
    empty={'rules':[],'questions':['What does finish mean?'],'coverage':[{'transition':'finish','disposition':'unresolved','reason':'Needs interpretation'}]}
    agent,_,_=setup(tmp_path/'empty',empty)
    result=propose(agent)
    assert result.ok and not result.output['validation']['valid']

@pytest.mark.skipif(not __import__('os').getenv('QUALIFICATION_LIVE'),reason='Opt-in local Rust integration')
def test_scripted_proposal_compiles_live(tmp_path):
    from agents.eflint_verifier.agent import EflintVerifierHandler
    provider=ScriptedLLMProvider({'qualification_draft':copy.deepcopy(DRAFT)})
    agent=QualificationProposer(provider,EflintVerifierHandler(runs_dir=tmp_path/'validation'),tmp_path/'proposals')
    result=propose(agent)
    assert result.ok,result.error
    assert result.output['validation']['valid'],result.output['validation']

def test_output_limit_override(tmp_path,monkeypatch):
    monkeypatch.setenv('QUALIFICATION_MAX_OUTPUT_TOKENS','12288')
    agent,provider,_=setup(tmp_path)
    original=provider.generate_json
    calls=[]
    def call(**kwargs):
        calls.append(kwargs)
        return original(**kwargs)
    monkeypatch.setattr(provider,'generate_json',call)
    result=propose(agent)
    assert result.ok,result.error
    assert calls[0]['max_tokens']==12288


def test_active_rule_edits_apply_without_acceptance_and_remain_editable(tmp_path):
    c, h, verifier = coordinator(tmp_path)
    pid = review(c).agent_result.artifacts_ref
    c.handle_message('u', 'Accept qualification proposal ' + pid, project_id='p')
    handler = c.registry.get('qualification_proposer')._handler
    before = (handler.root() / pid / 'proposal.json').read_bytes()
    draft = copy.deepcopy(DRAFT)
    draft['rules'][0]['outputs'][0]['atom']['name'] = 'updated'
    draft['questions'] = ['Should another transition also map here?']
    handler.provider._queues.clear()
    handler.provider.register('qualification_draft', draft)
    calls = len(verifier.calls)
    revised = c.handle_message('u', f'Repair qualification proposal {pid}: use updated', project_id='p')
    assert not revised.needs_input, revised.reply
    out = revised.agent_result.output
    assert h.load('p', 'rules.qr') == out['rules_qr'] and 'updated.' in out['rules_qr']
    assert json.loads(h.load('p', 'qualification-accepted.json'))['proposal_id'] == out['id']
    assert out['draft']['questions'] == draft['questions']
    assert (handler.root() / pid / 'proposal.json').read_bytes() == before
    assert not c.qualification._qualification_stale(c.store.get('u', 'p'))
    assert 'Question:' not in revised.reply
    shown = c.handle_message('u', 'Show qualification proposal ' + out['id'], project_id='p')
    assert not shown.needs_input and 'These rules are active' in shown.reply
    assert 'Accept qualification proposal' not in shown.reply
    assert len(verifier.calls) == calls + 1  # Generation diagnostics only; no acceptance validation.
    second = c.handle_message('u', 'Change qualification rules: Keep this mapping', project_id='p')
    assert not second.needs_input, second.reply
    assert second.agent_result.output['parent_id'] == out['id']
    active = h.snapshot('p')
    older = c.handle_message('u', f'Repair qualification proposal {pid}: edit older proposal', project_id='p')
    assert older.needs_input and older.agent_result.ok
    assert h.snapshot('p') == active
    c = verification_coordinator(c, verifier)
    checked = c.handle_message('u', 'Verify against the eFLINT specification', project_id='p')
    assert checked.agent_result.ok, checked.reply
    assert verifier.calls[-1].payload['qualification'] == h.load('p', 'rules.qr')


@pytest.mark.parametrize('problem', ['empty', 'malformed', 'invalid', 'unavailable', 'concurrent', 'retired'])
def test_failed_active_rule_edits_preserve_current_rules(tmp_path, problem):
    c, h, verifier = coordinator(tmp_path)
    pid = review(c).agent_result.artifacts_ref
    c.handle_message('u', 'Accept qualification proposal ' + pid, project_id='p')
    handler = c.registry.get('qualification_proposer')._handler
    draft = copy.deepcopy(DRAFT)
    if problem == 'empty':
        draft.update(rules=[], questions=['Which mapping?'])
        draft['coverage'][0]['disposition'] = 'unresolved'
    elif problem == 'malformed':
        draft['rules'][0]['outputs'] = []
    elif problem == 'retired':
        project = c.store.get('u', 'p'); project.state = 'RETIRED'; c.store.save(project)
    elif problem == 'invalid':
        verifier.valid = False
    elif problem == 'unavailable':
        verifier.handle = lambda request: (_ for _ in ()).throw(ConnectionError('unavailable'))
    handler.provider._queues.clear()
    handler.provider.register('qualification_draft', draft)
    if problem == 'concurrent':
        original = handler.provider.generate_json
        def change(**kwargs):
            h.save('p', 'rules.qr', 'newer rules')
            return original(**kwargs)
        handler.provider.generate_json = change
    active = h.load('p', 'rules.qr')
    response = c.handle_message('u', f'Repair qualification proposal {pid}: change mapping', project_id='p')
    assert response.needs_input
    assert h.load('p', 'rules.qr') == ('newer rules' if problem == 'concurrent' else active)
    assert json.loads(h.load('p', 'qualification-accepted.json'))['proposal_id'] == pid


def test_missing_qualification_agent_is_reported_clearly(tmp_path):
    c, h, _ = coordinator(tmp_path)
    c = Coordinator(registry=AgentRegistry({}, {}, {}), store=c.store, handoff=c.handoff,
                    machine=c.machine, classifier=c.classifier)
    response = c.handle_message('u', 'Propose qualification rules.', project_id='p')
    assert response.needs_input
    assert response.reply == 'The qualification proposer is unavailable.'
