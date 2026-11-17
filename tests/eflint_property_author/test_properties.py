import copy
import json
from pathlib import Path

import pytest

from agents.contract import AgentManifest, AgentRequest, AgentResult, AgentRegistry, InProcessAgent
from agents.coordinator.coordinator import Coordinator
from agents.coordinator.handoff import ModelHandoff, PROPERTIES_ACCEPTED, PROPERTIES_LTL, PROPERTIES_RESULT
from agents.coordinator.intent import HeuristicIntentClassifier
from agents.coordinator.projects.json_store import JsonProjectStore
from agents.coordinator.projects.models import Project
from agents.coordinator.state.machine import StateMachine
from agents.eflint_property_author.agent import EflintPropertyAuthor, Draft, INTENTS, Term, fingerprint, render, term
from agents.text_to_bpmn.pipeline.llm.mock import ScriptedLLMProvider

MODEL = {'language': 'eflint', 'source': 'Fact flag Identified by String.\n+flag("set").\n'}
ATOM = {'name': 'flag', 'arguments': [{'kind': 'string', 'value': 'set'}]}
DRAFT = {'properties': [{'id': 'flag-remains', 'requirement': 'Flag stays set',
    'interpretation': 'The initialized flag holds at every state.',
    'formula': {'op': 'Globally', 'operands': [{'op': 'Holds', 'atom': ATOM}]}}], 'questions': []}


class Verifier:
    def __init__(self):
        self.calls = []
        self.valid = True
        self.hook = lambda request: None

    def manifest(self):
        return AgentManifest(name='eflint_verifier')

    def handle(self, request):
        self.calls.append(request)
        self.hook(request)
        return AgentResult(agent='eflint_verifier', intent=request.intent,
            output={'verdict': 'passed' if self.valid else 'failed', 'summary': 'holds within bound 30'},
            error=None if self.valid else 'Unknown constructor', status='succeeded' if self.valid else 'failed')


def setup(tmp_path, draft=None):
    provider = ScriptedLLMProvider({'eflint_property_draft': [copy.deepcopy(draft if draft is not None else DRAFT), copy.deepcopy(DRAFT)]})
    calls = []
    original = provider.generate_json
    def generate(**kwargs):
        calls.append(kwargs)
        return original(**kwargs)
    provider.generate_json = generate
    verifier = Verifier()
    author = EflintPropertyAuthor(provider, verifier, tmp_path / 'runs')
    return author, verifier, calls


def propose(author, **overrides):
    inputs = {'model': MODEL, 'requirements': 'Flag stays set', **overrides}
    return author.handle(AgentRequest(intent='propose_eflint_properties', project_id='p', payload={'inputs': inputs}))


def coordinator(tmp_path, draft=None):
    author, verifier, calls = setup(tmp_path, draft)
    registry = AgentRegistry({'eflint_property_author': InProcessAgent(author), 'eflint_verifier': InProcessAgent(verifier)},
        {**{i: 'eflint_property_author' for i in INTENTS}, 'verify_eflint': 'eflint_verifier'})
    store = JsonProjectStore(tmp_path / 'projects')
    store.create(Project(id='p', user_id='u', name='Test', description='Test', state='VERIFIED'))
    handoff = ModelHandoff(tmp_path / 'handoff')
    handoff.save('p', 'spec.eflint', MODEL['source'])
    c = Coordinator(registry=registry, store=store, handoff=handoff,
        machine=StateMachine.from_config(Path('config/project-states.json')))
    return c, author, verifier, calls


def chat(c, text, user='u'):
    return c.handle_message(user, text, project_id='p')


def test_draft_and_validation_contract_dependencies_zero_and_immutable_revision(tmp_path):
    author, verifier, calls = setup(tmp_path)
    model = {**MODEL, 'dependencies': {'extra.eflint': 'Fact extra.'}}
    first = propose(author, model=model, options={'max_states': 0})
    assert first.ok, first.error
    assert first.output['validation']['valid']
    assert 'And Open Facts = None.' in first.output['ltl']
    body = verifier.calls[0].payload
    assert body['operation'] == 'validate' and body['target'] == 'model-check'
    assert body['physical']['dependencies'] == model['dependencies']
    assert body['options']['max_states'] == 0
    assert 'normative' not in body and 'qualification' not in body
    saved = (author.root() / first.artifacts_ref / 'proposal.json').read_text()
    revised = author.handle(AgentRequest(intent='revise_eflint_properties', project_id='p',
        payload={'proposal_id': first.artifacts_ref, 'feedback': 'Keep the interpretation'}))
    assert revised.ok and revised.artifacts_ref != first.artifacts_ref
    assert (author.root() / first.artifacts_ref / 'proposal.json').read_text() == saved
    validated = author.handle(AgentRequest(intent='validate_eflint_properties', project_id='p',
        payload={'proposal_id': first.artifacts_ref}))
    assert validated.ok and len(calls) == 2


def test_review_accept_check_stale_ownership_and_lifecycle(tmp_path):
    c, author, verifier, calls = coordinator(tmp_path)
    response = chat(c, 'Propose eFLINT properties: Flag stays set; bound 0')
    assert response.agent_result, response.reply
    proposal = response.agent_result.artifacts_ref
    assert response.needs_input and response.state == 'VERIFIED'
    assert all(x.payload['operation'] == 'validate' for x in verifier.calls)
    assert c.handoff.load('p', PROPERTIES_ACCEPTED) is None
    assert 'not been accepted' in chat(c, 'Check eFLINT properties ' + proposal).reply
    assert 'existing project' in chat(c, 'Accept eFLINT properties ' + proposal, user='other').reply
    accepted = chat(c, 'Accept eFLINT properties ' + proposal)
    assert accepted.agent_result.ok, accepted.reply
    assert accepted.state == 'VERIFIED' and len(calls) == 1
    assert verifier.calls[-1].payload['options']['max_states'] == 0
    assert verifier.calls[-1].payload['options']['verbose'] is True
    assert verifier.calls[-1].payload['operation'] == 'model-check'
    assert c.handoff.load('p', PROPERTIES_LTL) == response.agent_result.output['ltl']
    assert response.agent_result.output['ltl'] in accepted.reply
    assert accepted.agent_result.output['property_bound'] == 0
    assert accepted.agent_result.output['property_review'][0]['requirement'] == 'Flag stays set'
    assert c.handoff.load('p', 'checks.analysis') is None
    assert chat(c, 'Check eFLINT properties').agent_result.ok
    revised = chat(c, f'Revise eFLINT properties {proposal}: use bound 2')
    assert revised.agent_result.output['inputs']['options']['max_states'] == 2
    assert not revised.needs_input, revised.reply
    assert json.loads(c.handoff.load('p', PROPERTIES_ACCEPTED))['proposal_id'] == revised.agent_result.artifacts_ref
    assert c.handoff.load('p', PROPERTIES_RESULT) is None
    assert chat(c, 'Check eFLINT properties ' + revised.agent_result.artifacts_ref).agent_result.ok
    c.handoff.save('p', 'spec.eflint', 'Fact different.')
    assert 'stale' in chat(c, 'Check eFLINT properties').reply
    assert 'Original requirements' in chat(c, 'Show eFLINT properties ' + proposal).reply


def test_open_questions_do_not_block_property_acceptance(tmp_path):
    draft = copy.deepcopy(DRAFT)
    draft['questions'] = ['Which flag?']
    c, _, verifier, _ = coordinator(tmp_path, draft)
    proposal = chat(c, 'Propose eFLINT properties: Flag stays set')
    pid = proposal.agent_result.artifacts_ref
    assert 'Open questions do not block acceptance' in proposal.reply
    assert 'Accept eFLINT properties ' + pid in proposal.reply
    accepted = chat(c, 'Accept eFLINT properties ' + pid)
    assert accepted.agent_result.ok, accepted.reply
    assert verifier.calls[-1].payload['operation'] == 'model-check'
    assert json.loads(c.handoff.load('p', PROPERTIES_ACCEPTED))['proposal_id'] == pid


@pytest.mark.parametrize('problem', ['invalid', 'malformed'])
def test_blocking_drafts_are_preserved_and_cannot_run(tmp_path, problem):
    draft = copy.deepcopy(DRAFT)
    if problem == 'malformed':
        draft['properties'][0]['formula'] = {'op': 'Globally', 'operands': []}
    c, author, verifier, _ = coordinator(tmp_path, draft)
    if problem == 'invalid':
        verifier.valid = False
    result = chat(c, 'Propose eFLINT properties: Flag stays set')
    pid = result.agent_result.artifacts_ref
    assert (author.root() / pid / 'proposal.json').exists()
    accepted = chat(c, 'Accept eFLINT properties ' + pid)
    assert accepted.needs_input
    assert not any(x.payload['operation'] == 'model-check' for x in verifier.calls)
    assert c.handoff.load('p', PROPERTIES_ACCEPTED) is None


@pytest.mark.parametrize('during', ['validate', 'model-check'])
def test_specification_changes_during_acceptance(tmp_path, during):
    c, author, verifier, _ = coordinator(tmp_path)
    pid = chat(c, 'Propose eFLINT properties: Flag stays set').agent_result.artifacts_ref
    def change(req):
        if req.payload['operation'] == during:
            c.handoff.save('p', 'spec.eflint', 'Fact changed.')
    verifier.hook = change
    response = chat(c, 'Accept eFLINT properties ' + pid)
    assert response.needs_input
    if during == 'validate':
        assert c.handoff.load('p', PROPERTIES_ACCEPTED) is None
        assert not any(x.payload['operation'] == 'model-check' for x in verifier.calls)
    else:
        assert response.agent_result.output['outdated']
        assert json.loads(c.handoff.load('p', PROPERTIES_RESULT))['output']['outdated']


def test_explicit_commands_bypass_classifier_and_natural_language_routes(tmp_path):
    classifier = HeuristicIntentClassifier()
    assert classifier.classify('Check that the flag always holds in eFLINT').intent == 'propose_eflint_properties'
    assert classifier.classify('Check these properties: flag never disappears', context={'attachments': ['eflint']}).intent == 'propose_eflint_properties'
    c, _, _, _ = coordinator(tmp_path)
    c.classifier = type('Never', (), {'classify': lambda *a, **k: pytest.fail('Unexpected classifier call')})()
    assert chat(c, 'Propose eFLINT properties: Flag stays set').agent_result.ok


def test_malformed_output_service_failure_and_input_limit(tmp_path, monkeypatch):
    author, verifier, calls = setup(tmp_path, {'nonsense': True})
    result = propose(author)
    assert result.ok and not result.output['validation']['valid'] and not verifier.calls
    author, verifier, calls = setup(tmp_path / 'service')
    verifier.handle = lambda req: (_ for _ in ()).throw(ConnectionError('unreachable'))
    result = propose(author)
    assert result.ok and result.output['ltl'] and 'unreachable' in result.output['validation']['error']
    monkeypatch.setenv('EFLINT_PROPERTIES_MAX_INPUT_CHARS', '1')
    assert not propose(author).ok and len(calls) == 1


def test_render_multiple_properties_rejects_injection_and_variables_in_start():
    draft = copy.deepcopy(DRAFT)
    other = copy.deepcopy(draft['properties'][0]); other['id'] = 'another'
    draft['properties'].append(other)
    assert render(Draft.model_validate(draft)).count('Property ') == 2
    other['id'] = 'bad. Property injected'
    with pytest.raises(ValueError):
        render(Draft.model_validate(draft))
    draft = copy.deepcopy(DRAFT)
    draft['properties'][0]['start'] = [{'operation': 'create', 'atom': {'name': 'flag', 'arguments': [{'kind': 'variable', 'value': 'flag'}]}}]
    with pytest.raises(ValueError, match='variables'):
        render(Draft.model_validate(draft))


def test_agent_rejects_wrong_owner_and_stale_model(tmp_path):
    author, _, _ = setup(tmp_path)
    first = propose(author)
    assert not author.handle(AgentRequest(intent='show_eflint_properties', project_id='another',
        payload={'proposal_id': first.artifacts_ref})).ok
    changed = {**first.output['inputs'], 'model': {**MODEL, 'source': 'Fact changed.'}}
    assert not author.handle(AgentRequest(intent='revise_eflint_properties', project_id='p',
        payload={'proposal_id': first.artifacts_ref, 'inputs': changed, 'feedback': 'Revise'})).ok


def test_natural_language_with_attachment_and_composed_routing(tmp_path):
    classifier = HeuristicIntentClassifier()
    assert classifier.classify('Check LTL properties of the Petri net against eFLINT').intent == 'verify_eflint'
    assert classifier.classify('Generate eFLINT: employees must always register').intent == 'generate_eflint'
    c, _, verifier, _ = coordinator(tmp_path)
    c.handoff.discard('p', 'spec.eflint')
    response = chat(c, 'Check that the flag always holds in eFLINT\n```eflint\n' + MODEL['source'] + '\n```')
    assert response.agent_result.ok, response.reply
    assert response.agent_result.output['inputs']['model']['source'].strip() == MODEL['source'].strip()
    assert all(r.payload['operation'] == 'validate' for r in verifier.calls)


def test_deleted_spec_during_check_keeps_outdated_result(tmp_path):
    c, _, verifier, _ = coordinator(tmp_path)
    pid = chat(c, 'Propose eFLINT properties: Flag stays set').agent_result.artifacts_ref
    def remove(req):
        if req.payload['operation'] == 'model-check':
            c.handoff.discard('p', 'spec.eflint')
    verifier.hook = remove
    response = chat(c, 'Accept eFLINT properties ' + pid)
    assert response.agent_result.output['outdated'] and response.needs_input


def test_rejected_acceptance_shows_cause_and_new_proposal_recovery(tmp_path):
    c, _, verifier, calls = coordinator(tmp_path)
    verifier.valid = False
    proposal = chat(c, 'Propose eFLINT properties: Flag stays set')
    pid = proposal.agent_result.artifacts_ref
    assert proposal.reply.index('VALIDATION FAILED') < proposal.reply.index('Original requirements')
    assert 'Unknown constructor' in proposal.reply
    assert f'Accept eFLINT properties {pid}' not in proposal.reply
    rejected = chat(c, f'Accept eFLINT properties {pid}')
    assert 'Validation error: Unknown constructor' in rejected.reply
    assert f'Validate eFLINT properties {pid}' in rejected.reply
    assert 'new proposal ID' in rejected.reply
    assert not rejected.agent_result.ok
    assert rejected.agent_result.output['ltl'] == proposal.agent_result.output['ltl']
    assert rejected.agent_result.output['validation']['error'] == 'Unknown constructor'
    assert c.handoff.load('p', PROPERTIES_ACCEPTED) is None
    assert not any(r.payload['operation'] == 'model-check' for r in verifier.calls)
    verifier.valid = True
    validated = chat(c, f'Validate eFLINT properties {pid}')
    new_id = validated.agent_result.artifacts_ref
    assert new_id != pid
    assert f'Accept eFLINT properties {new_id}' in validated.reply
    assert 'Unknown constructor' in chat(c, f'Accept eFLINT properties {pid}').reply
    accepted = chat(c, f'Accept eFLINT properties {new_id}')
    assert accepted.agent_result.ok, accepted.reply
    assert len(calls) == 1  # revalidation and acceptance do not use AI


@pytest.mark.parametrize('name', ['Manager', 'Employee', 'LaptopBag', 'UWV', 'Concert-Ticket'])
def test_capitalized_nullary_terms_render_as_string_literals(name):
    literal = Term(kind='string', value=name)
    legacy = Term(kind='constructor', value=name)
    assert term(legacy) == term(literal) == json.dumps(name)
    assert term(legacy, concrete=True) == json.dumps(name)
    nested = Term(kind='constructor', value='request', arguments=[legacy])
    assert term(nested) == f'request({json.dumps(name)})'


def test_capitalized_names_with_arguments_are_still_rejected():
    with pytest.raises(ValueError, match='Unsupported analysis identifier'):
        term(Term(kind='constructor', value='Manager', arguments=[Term(kind='string', value='x')]))
    with pytest.raises(ValueError, match='Unsupported analysis identifier'):
        term(Term(kind='constructor', value='Manager. Property injected'))


def test_saved_failed_singleton_draft_can_be_revalidated_without_ai(tmp_path):
    author, verifier, calls = setup(tmp_path)
    draft = copy.deepcopy(DRAFT)
    observation = draft['properties'][0]['formula']['operands'][0]['atom']
    observation.update(name='manager', arguments=[{'kind': 'constructor', 'value': 'Manager'}])
    inputs = {'model': {'language': 'eflint', 'source': 'Fact manager Identified by Manager. +manager(Manager).'},
              'requirements': 'Manager remains present', 'options': {'max_states': 1}}
    old = {'id': 'legacy-singleton', 'project_id': 'p', 'inputs': inputs,
           'model_fingerprint': fingerprint(inputs['model']), 'draft': draft, 'ltl': '',
           'validation': {'valid': False, 'error': "Unsupported analysis identifier: 'Manager'"}}
    path = author.root() / old['id'] / 'proposal.json'
    path.parent.mkdir(parents=True)
    saved = json.dumps(old)
    path.write_text(saved)
    result = author.handle(AgentRequest(intent='validate_eflint_properties', project_id='p',
        payload={'proposal_id': old['id']}))
    assert result.ok and result.output['validation']['valid'], result.model_dump()
    assert '(Holds manager("Manager"))' in result.output['ltl']
    assert verifier.calls[0].payload['analysis'] == result.output['ltl']
    assert path.read_text() == saved
    assert result.artifacts_ref != old['id'] and not calls


def test_check_failure_retains_exact_formula_and_diagnostic_for_display(tmp_path):
    c, _, verifier, _ = coordinator(tmp_path)
    proposal = chat(c, 'Propose eFLINT properties: Flag stays set')
    original = verifier.handle
    def fail_check(request):
        if request.payload['operation'] == 'model-check':
            return AgentResult(agent='eflint_verifier', intent=request.intent, status='failed',
                error='The model checker timed out', output={'operation': 'model-check'})
        return original(request)
    verifier.handle = fail_check
    result = chat(c, f'Accept eFLINT properties {proposal.agent_result.artifacts_ref}')
    assert result.needs_input and not result.agent_result.ok
    assert 'The model checker timed out' in result.reply
    assert proposal.agent_result.output['ltl'] in result.reply
    assert result.agent_result.output['ltl'] == proposal.agent_result.output['ltl']
    assert result.agent_result.output['property_review'][0]['id'] == 'flag-remains'


def test_active_property_edits_apply_and_check_without_acceptance(tmp_path):
    c, author, verifier, _ = coordinator(tmp_path)
    pid = chat(c, 'Propose eFLINT properties: Flag stays set').agent_result.artifacts_ref
    assert not chat(c, 'Accept eFLINT properties ' + pid).needs_input
    original = (author.root() / pid / 'proposal.json').read_bytes()
    draft = copy.deepcopy(DRAFT)
    draft['properties'][0]['formula']['op'] = 'Eventually'
    draft['questions'] = ['Should this also hold at all earlier states?']
    author.provider._queues.clear()
    author.provider.register('eflint_property_draft', draft)
    calls = len(verifier.calls)
    revised = chat(c, f'Revise eFLINT properties {pid}: eventually holds, bound 2')
    assert not revised.needs_input, revised.reply
    out = revised.agent_result.output
    assert 'Eventually' in c.handoff.load('p', PROPERTIES_LTL)
    assert json.loads(c.handoff.load('p', PROPERTIES_ACCEPTED))['proposal_id'] == out['id']
    assert c.handoff.load('p', PROPERTIES_RESULT) is None
    assert (author.root() / pid / 'proposal.json').read_bytes() == original
    assert 'Question:' not in revised.reply and 'Accept' not in revised.reply
    shown = chat(c, 'Show eFLINT properties ' + out['id'])
    assert 'Active property set' in shown.reply and 'Accept eFLINT properties' not in shown.reply
    assert len(verifier.calls) == calls + 1
    assert verifier.calls[-1].payload['operation'] == 'validate'
    calls = len(verifier.calls)
    checked = chat(c, 'Check eFLINT properties')
    assert len(verifier.calls) == calls + 1
    assert verifier.calls[-1].payload['operation'] == 'model-check'
    assert verifier.calls[-1].payload['analysis'] == out['ltl']
    assert checked.agent_result.output['property_proposal_id'] == out['id']
    assert not checked.needs_input
    again = chat(c, f'Revise eFLINT properties {out["id"]}: use bound 3')
    assert not again.needs_input, again.reply
    assert again.agent_result.output['parent_id'] == out['id']
    assert c.handoff.load('p', PROPERTIES_RESULT) is None
    active = c.handoff.snapshot('p')
    older = chat(c, f'Revise eFLINT properties {pid}: use bound 4')
    assert older.agent_result.ok and older.needs_input
    assert c.handoff.snapshot('p') == active


@pytest.mark.parametrize('problem', ['empty', 'malformed', 'invalid', 'unavailable', 'concurrent', 'retired',
                                     'retired_during', 'deleted'])
def test_failed_active_property_edits_preserve_current_properties(tmp_path, problem):
    c, author, verifier, _ = coordinator(tmp_path)
    pid = chat(c, 'Propose eFLINT properties: Flag stays set').agent_result.artifacts_ref
    chat(c, 'Accept eFLINT properties ' + pid)
    before = c.handoff.snapshot('p')
    draft = copy.deepcopy(DRAFT)
    if problem == 'empty':
        draft.update(properties=[], questions=['Which property?'])
    elif problem == 'malformed':
        draft['properties'][0]['formula'] = {'op': 'Globally', 'operands': []}
    elif problem == 'retired':
        project = c.store.get('u', 'p'); project.state = 'RETIRED'; c.store.save(project)
    elif problem == 'invalid':
        verifier.valid = False
    elif problem == 'unavailable':
        verifier.handle = lambda request: (_ for _ in ()).throw(ConnectionError('unavailable'))
    author.provider._queues.clear()
    author.provider.register('eflint_property_draft', draft)
    if problem in ('concurrent', 'retired_during', 'deleted'):
        original = author.provider.generate_json
        def change(**kwargs):
            if problem == 'concurrent':
                c.handoff.save('p', PROPERTIES_LTL, 'newer properties')
            elif problem == 'deleted':
                c.delete_project(c.store.get('u', 'p'))
            else:
                project = c.store.get('u', 'p'); project.state = 'RETIRED'; c.store.save(project)
            return original(**kwargs)
        author.provider.generate_json = change
    response = chat(c, f'Revise eFLINT properties {pid}: change property')
    assert response.needs_input
    if problem == 'deleted':
        assert c._load('u', 'p') is None
    elif problem == 'concurrent':
        assert c.handoff.load('p', PROPERTIES_LTL) == 'newer properties'
    else:
        assert c.handoff.snapshot('p') == before
    if problem != 'deleted':
        assert json.loads(c.handoff.load('p', PROPERTIES_ACCEPTED))['proposal_id'] == pid


def test_unaccepted_property_revision_stays_a_draft(tmp_path):
    c, _, _, _ = coordinator(tmp_path)
    pid = chat(c, 'Propose eFLINT properties: Flag stays set').agent_result.artifacts_ref
    response = chat(c, f'Revise eFLINT properties {pid}: bound 2')
    assert response.agent_result.ok and response.needs_input
    assert c.handoff.load('p', PROPERTIES_LTL) is None
    assert c.handoff.load('p', PROPERTIES_ACCEPTED) is None


def test_edit_during_property_check_invalidates_older_result(tmp_path):
    c, _, verifier, _ = coordinator(tmp_path)
    pid = chat(c, 'Propose eFLINT properties: Flag stays set').agent_result.artifacts_ref
    chat(c, 'Accept eFLINT properties ' + pid)
    revised_ids = []
    def revise_during_check(request):
        if request.payload['operation'] == 'model-check':
            revised = chat(c, f'Revise eFLINT properties {pid}: bound 2')
            assert not revised.needs_input, revised.reply
            revised_ids.append(revised.agent_result.artifacts_ref)
    verifier.hook = revise_during_check
    checked = chat(c, 'Check eFLINT properties')
    assert checked.needs_input and checked.agent_result.output['outdated']
    assert json.loads(c.handoff.load('p', PROPERTIES_ACCEPTED))['proposal_id'] == revised_ids[0]
    assert c.handoff.load('p', PROPERTIES_RESULT) is None


@pytest.mark.parametrize('changed', [True, False])
def test_attached_specification_replacement_invalidates_lifecycle(tmp_path, changed):
    c, _, _, _ = coordinator(tmp_path)
    source = MODEL['source'] + ('\nFact extra.' if changed else '')
    response = chat(c, 'Propose eFLINT properties: Flag stays set\n```eflint\n' + source + '\n```')
    project = c.store.get('u', 'p')
    assert c.handoff.load('p', 'spec.eflint').strip() == source.strip()
    # A replaced specification makes earlier verification obsolete; an identical one does not.
    assert (project.state != 'VERIFIED') == changed, response.reply
    assert any(e.action == 'reviseDescription' for e in project.history) == changed


def test_attached_specification_rejected_in_retired_project(tmp_path):
    c, _, _, _ = coordinator(tmp_path)
    project = c.store.get('u', 'p'); project.state = 'RETIRED'; c.store.save(project)
    response = chat(c, 'Propose eFLINT properties: Flag stays set\n```eflint\nFact other.\n```')
    assert response.needs_input
    assert c.handoff.load('p', 'spec.eflint') == MODEL['source']
