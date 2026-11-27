"""Scripted conversation contracts and end-to-end coordinator behavior, without network."""
import copy
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from agents.contract import AgentRequest, InProcessAgent
from agents.coordinator import handoff as H
from agents.coordinator.commands.qualification import conversation_ref, set_conversation_ref
from agents.coordinator.coordinator import Coordinator
from agents.coordinator.projects.json_store import JsonProjectStore
from agents.coordinator.projects.models import Project
from agents.qualification_proposer.agent import QualificationProposer
from agents.text_to_bpmn.pipeline.llm.base import LLMError
from agents.text_to_bpmn.pipeline.llm.mock import ScriptedLLMProvider

from tests.qualification_proposer.test_proposals import (DRAFT, INPUTS, Verifier, coordinator,
                                                        verification_coordinator, question, review_turn)


def chat(c, text):
    return c.handle_message('u', text, project_id='p')


def handler(c):
    return c.registry.get('qualification_proposer')._handler


def script(c, *turns):
    provider = handler(c).provider
    provider._queues.clear()
    provider.register('qualification_conversation', list(turns))
    return provider


def ref(c):
    return conversation_ref(c.store.get('u', 'p'))


def test_complete_conversation_and_restart_persistence(tmp_path):
    c, h, verifier = coordinator(tmp_path)
    decision = dict(topic='finish', meaning='Register the case', evidence='Yes, completion is registration')
    provider = script(c, question(), question('Does registration require any additional condition?', [decision]),
                      question('Should the registration event be triggered immediately?', [decision]), review_turn())
    first = chat(c, 'Propose qualification rules: keep the registration mapping conditional on completion.')
    assert first.intent == 'converse_qualification' and first.needs_input
    assert first.agent_result.output['phase'] == 'questioning'
    assert len(provider.calls) == 1 and not verifier.calls
    assert 'keep the registration mapping' in provider.calls[0].prompt
    initial_id = ref(c).revision_id
    path = handler(c).root() / initial_id / 'conversation.json'
    initial = path.read_bytes()
    # Reconstruct coordinator, store AND agent; only files carry the conversation.
    resumed_handler = QualificationProposer(provider, verifier, handler(c).root())
    c = verification_coordinator(c, verifier)
    c.registry._agents['qualification_proposer'] = InProcessAgent(resumed_handler)
    c = Coordinator(registry=c.registry, store=JsonProjectStore(tmp_path / 'projects'), handoff=c.handoff,
                    machine=c.machine, classifier=c.classifier)
    assert chat(c, 'Yes, completion is registration').agent_result.output['phase'] == 'questioning'
    assert 'Register the case' in chat(c, 'No other condition applies.').agent_result.output['decisions'][0]['meaning']
    review = chat(c, 'Yes')
    out = review.agent_result.output
    assert out['phase'] == 'review' and out['proposal']['validation']['valid']
    assert len(verifier.calls) == 1 and len(provider.calls) == 4
    assert path.read_bytes() == initial
    transcript = json.loads(provider.calls[-1].prompt)['transcript']
    assert [e['content'] for e in transcript if e['role'] == 'user'] == [
        'Propose qualification rules: keep the registration mapping conditional on completion.',
        'Yes, completion is registration', 'No other condition applies.']
    assert h.load('p', H.QUALIFICATION) is None
    assert 'Compilation: valid' in review.reply and 'Omitted mappings: none' in review.reply
    proposal_id = out['proposal_id']
    accepted = chat(c, 'yes, use these rules')
    assert accepted.state == 'MODEL_READY_FOR_VERIFICATION' and not accepted.needs_input
    assert h.load('p', H.QUALIFICATION) == out['proposal']['rules_qr']
    assert ref(c).status == 'completed' and len(provider.calls) == 4
    assert len(verifier.calls) == 2
    assert json.loads(h.load('p', 'qualification-accepted.json'))['proposal_id'] == proposal_id
    assert json.loads(h.load('p', 'qualification-history.json'))[-1]['proposal_id'] == proposal_id


@pytest.mark.parametrize('answer', [
    'yes', 'okay', 'What does a normative guard mean?',
    'Actually, I meant completion rather than permission to start.',
    'Do not start over; the qualification mapping still means registration.',
    'We verify the process after the clerk has reviewed the application; this answer is about the '
    'registration event and should never generate a new process or verify the current model.',
    'yes, use these rules, but only after a supervisor approves',
])
def test_ordinary_answers_bypass_classification(tmp_path, answer):
    c, h, verifier = coordinator(tmp_path)
    provider = script(c, question(), question('Who performs finish?'))
    chat(c, 'Propose qualification rules')
    response = chat(c, answer)
    assert response.agent_result.ok, response.reply
    assert json.loads(provider.calls[-1].prompt)['message'] == answer
    assert response.agent_result.output['phase'] == 'questioning'
    assert len(provider.calls) == 2 and not verifier.calls and h.load('p', H.QUALIFICATION) is None


def test_explanation_correction_and_deferred_mapping(tmp_path):
    c, h, verifier = coordinator(tmp_path)
    h.save('p', H.PETRI_NET_TEXT, INPUTS['physical']['source'] + 'transition inspect: done -> done\n')
    draft = copy.deepcopy(DRAFT)
    draft['coverage'].append(dict(transition='inspect', disposition='unresolved', reason='User deferred the inspection meaning'))
    draft['questions'] = ['What does inspect mean?']
    explanation = question('Does finish register the case?')
    explanation['reply'] = 'A trigger fires the named normative event.'
    corrected = question('What does inspect mean?', [dict(topic='finish', meaning='Registration', evidence='Correction from user')])
    provider = script(c, question(), explanation, corrected, review_turn(draft))
    chat(c, 'Propose qualification rules')
    assert 'A trigger fires' in chat(c, 'Explain trigger first').reply
    chat(c, 'Correction: finish registers the case, it does not authorize it')
    review = chat(c, 'Leave inspect out for now')
    assert 'inspect: unresolved' in review.reply and 'What does inspect mean?' in review.reply
    assert 'inspect' not in review.agent_result.output['proposal']['rules_qr']
    assert len(provider.calls) == 4 and len(verifier.calls) == 1
    accepted = chat(c, 'Use these rules')
    assert not accepted.needs_input
    assert 'inspect' not in h.load('p', H.QUALIFICATION)


def test_approval_with_correction_revises_and_requires_new_approval(tmp_path):
    c, h, verifier = coordinator(tmp_path)
    updated = copy.deepcopy(DRAFT)
    updated['rules'][0]['fluents'] = [dict(place='done', value=1)]
    provider = script(c, question(), review_turn(), review_turn(updated))
    chat(c, 'Propose qualification rules')
    first = chat(c, 'Yes').agent_result.output['proposal_id']
    revised = chat(c, 'Yes, use these rules, but require a token in done')
    second = revised.agent_result.output['proposal_id']
    assert first != second and h.load('p', H.QUALIFICATION) is None
    assert 'Fluents' in revised.reply and len(provider.calls) == 3
    chat(c, 'yes, use these rules')
    assert json.loads(h.load('p', 'qualification-accepted.json'))['proposal_id'] == second
    assert len(provider.calls) == 3 and len(verifier.calls) == 3


def test_explicit_accept_with_correction_revises_instead_of_activating(tmp_path):
    c, h, _ = coordinator(tmp_path)
    provider = script(c, question(), review_turn(), review_turn())
    chat(c, 'Propose qualification rules')
    first = chat(c, 'Yes').agent_result.output['proposal_id']
    response = chat(c, f'Accept qualification proposal {first}: clarify the completion condition')
    assert response.agent_result.output['proposal_id'] != first
    assert len(provider.calls) == 3 and h.load('p', H.QUALIFICATION) is None
    assert not chat(c, 'yes').needs_input


def test_showing_current_proposal_keeps_approval_bound_to_review(tmp_path):
    c, h, verifier = coordinator(tmp_path)
    chat(c, 'Propose qualification rules')
    proposal_id = chat(c, 'Yes').agent_result.output['proposal_id']
    shown = chat(c, 'Show qualification proposal ' + proposal_id)
    assert shown.agent_result.output['id'] == proposal_id and ref(c).status == 'active'
    verifier.valid = False
    before = ref(c)
    failed = chat(c, 'Accept qualification proposal ' + proposal_id)
    assert failed.needs_input and ref(c) == before and h.load('p', H.QUALIFICATION) is None
    verifier.valid = True
    assert not chat(c, 'yes, use these rules').needs_input


def test_accepting_identical_new_proposal_binds_its_id(tmp_path):
    c, h, _ = coordinator(tmp_path)
    script(c, question(), review_turn(), question(), review_turn())
    chat(c, 'Propose qualification rules')
    first = chat(c, 'Yes').agent_result.output['proposal_id']
    chat(c, 'Yes')
    chat(c, 'Propose qualification rules')
    second = chat(c, 'Yes').agent_result.output['proposal_id']
    assert first != second
    chat(c, 'Yes')
    assert ref(c).status == 'completed'
    assert json.loads(h.load('p', 'qualification-accepted.json'))['proposal_id'] == second
    assert len(json.loads(h.load('p', 'qualification-history.json'))) == 2


def test_pause_resume_cancel_and_start_over(tmp_path):
    c, h, verifier = coordinator(tmp_path)
    provider = script(c, question(), question('Who performs finish?'))
    first = chat(c, 'Propose qualification rules').agent_result.artifacts_ref
    assert 'paused' in chat(c, 'pause').reply and ref(c).status == 'paused'
    assert chat(c, 'resume qualification conversation').agent_result.artifacts_ref == first
    assert chat(c, 'Propose qualification rules.').agent_result.artifacts_ref == first
    assert len(provider.calls) == 1
    fresh = chat(c, 'Start over').agent_result
    assert fresh.artifacts_ref != first and fresh.output['parent_id'] is None
    assert len(provider.calls) == 2
    assert 'cancelled' in chat(c, 'cancel').reply
    assert 'no unfinished' in chat(c, 'resume').reply
    script(c, question())
    assert chat(c, 'Propose qualification rules').agent_result.output['parent_id'] is None
    assert not verifier.calls and h.load('p', H.QUALIFICATION) is None


def test_start_over_without_conversation_retains_project_command(tmp_path):
    c, _, verifier = coordinator(tmp_path)
    c = verification_coordinator(c, verifier)
    assert chat(c, 'Start over').intent == 'new_project'
    assert ref(c) is None and not handler(c).provider.calls


@pytest.mark.parametrize('command, intent', [
    ('Status', 'project_status'), ('List projects', 'list_projects'),
    ('Verify against the eFLINT specification', 'verify_eflint'),
    ('Generate eFLINT: Event other Holds when True.', 'generate_eflint'),
    ('Change qualification rules: Keep completion', 'repair_qualification'),
])
def test_explicit_other_commands_pause(tmp_path, command, intent):
    c, _, verifier = coordinator(tmp_path)
    c = verification_coordinator(c, verifier)
    provider = handler(c).provider
    chat(c, 'Propose qualification rules')
    old = ref(c).revision_id
    response = chat(c, command)
    assert response.intent == intent, response.reply
    assert ref(c).status == 'paused' and ref(c).revision_id == old
    assert len(provider.calls) == 1
    assert chat(c, 'Resume qualification conversation').agent_result.artifacts_ref == old


def test_natural_opening_preserves_constraints(tmp_path):
    c, _, verifier = coordinator(tmp_path)
    c = verification_coordinator(c, verifier)
    text = 'I need you to suggest suitable qualification mappings, but do not map uncertain actors.'
    from agents.coordinator.intent import IntentResult
    class Router:
        def classify(self, *args, **kwargs):
            return IntentResult(intent='propose_qualification')
    c.classifier = Router()
    result = chat(c, text)
    assert result.agent_result.ok, result.reply
    assert json.loads(handler(c).provider.calls[-1].prompt)['message'] == text


@pytest.mark.parametrize('changed', ['norms', 'net', 'context', 'rules', 'analysis'])
def test_changed_inputs_require_restart(tmp_path, changed):
    c, h, _ = coordinator(tmp_path)
    provider = script(c, question(), question())
    chat(c, 'Propose qualification rules')
    old = ref(c)
    if changed == 'context':
        p = c.store.get('u', 'p'); p.description = 'changed context'; c.store.save(p)
    else:
        file = {'norms': H.EFLINT, 'net': H.PETRI_NET_TEXT, 'rules': H.QUALIFICATION, 'analysis': H.ANALYSIS}[changed]
        h.save('p', file, INPUTS['physical']['source'] + '# changed' if changed == 'net' else 'changed')
    reply = chat(c, 'yes')
    assert 'Start over' in reply.reply and ref(c) == old and len(provider.calls) == 1
    assert chat(c, 'Start over').agent_result.output['parent_id'] is None
    assert len(provider.calls) == 2


def test_project_ownership_and_revision_checks(tmp_path):
    c, h, _ = coordinator(tmp_path)
    chat(c, 'Propose qualification rules')
    old = ref(c)
    other = Project(id='other', user_id='u', name='Other', state='VERIFIED', qualification_conversation=old)
    c.store.create(other)
    denied = c.handle_message('someone_else', 'Propose qualification rules', project_id='p')
    assert not denied.agent_result and denied.needs_input
    for intent, payload in [
        ('show_qualification_conversation', {'revision_id': old.revision_id}),
        ('converse_qualification', {'inputs': INPUTS, 'message': 'yes', 'previous_revision_id': old.revision_id}),
    ]:
        result = handler(c).handle(AgentRequest(intent=intent, project_id='other', payload=payload))
        assert not result.ok and 'does not belong' in result.error
    denied = c.handle_message('u', 'yes', project_id='other')
    assert 'not recorded' in denied.reply and ref(c) == old


@pytest.mark.parametrize('failure', ['provider', 'schema', 'size'])
def test_failure_preserves_prior_revision_and_all_answers(tmp_path, monkeypatch, failure):
    c, _, verifier = coordinator(tmp_path)
    provider = script(c, question(), review_turn())
    chat(c, 'Propose qualification rules')
    old = c.store.get('u', 'p')
    original = provider.generate_json
    if failure == 'provider':
        def unavailable(**kwargs):
            raise LLMError('provider temporarily unavailable')
        monkeypatch.setattr(provider, 'generate_json', unavailable)
    elif failure == 'schema':
        script(c, {'phase': 'questioning'})
    else:
        monkeypatch.setenv('QUALIFICATION_MAX_INPUT_CHARS', '1')
    failed = chat(c, 'Finish means register; retain this complete answer.')
    assert failed.needs_input and not failed.agent_result.ok
    assert c.store.get('u', 'p') == old and not verifier.calls
    monkeypatch.setattr(provider, 'generate_json', original)
    monkeypatch.delenv('QUALIFICATION_MAX_INPUT_CHARS', raising=False)
    script(c, review_turn())
    assert chat(c, 'Finish means register; retain this complete answer.').agent_result.output['phase'] == 'review'


def test_long_prior_answers_are_counted_without_truncation(tmp_path, monkeypatch):
    c, _, verifier = coordinator(tmp_path)
    provider = script(c, question(), question('Who registers the case?'), review_turn())
    chat(c, 'Propose qualification rules')
    long_answer = 'The clerk verifies completion of the process. ' * 100
    assert chat(c, long_answer).agent_result.ok
    saved = ref(c)
    # The next prompt includes the long earlier answer; a smaller cap rejects it.
    monkeypatch.setenv('QUALIFICATION_MAX_INPUT_CHARS', '12000')
    failed = chat(c, 'The clerk')
    assert failed.needs_input and 'not been truncated' in failed.reply
    assert ref(c) == saved and len(provider.calls) == 2 and not verifier.calls
    monkeypatch.setenv('QUALIFICATION_MAX_INPUT_CHARS', '30000')
    assert chat(c, 'The clerk').agent_result.ok
    assert long_answer in [e['content'] for e in json.loads(provider.calls[-1].prompt)['transcript']]


def test_stale_agent_inputs_fail_before_provider_call(tmp_path):
    c, _, _ = coordinator(tmp_path)
    first = chat(c, 'Propose qualification rules').agent_result.artifacts_ref
    changed = copy.deepcopy(INPUTS)
    changed['context'] = 'different context'
    result = handler(c).handle(AgentRequest(intent='converse_qualification', project_id='p', payload={
        'inputs': changed, 'message': 'yes', 'previous_revision_id': first}))
    assert not result.ok and 'stale' in result.error
    assert len(handler(c).provider.calls) == 1


def test_validation_outage_preserves_review_and_can_accept_after_recovery(tmp_path, monkeypatch):
    c, h, verifier = coordinator(tmp_path)
    chat(c, 'Propose qualification rules')
    original = verifier.handle
    def unavailable(request):
        raise ConnectionError('composition service unavailable')
    monkeypatch.setattr(verifier, 'handle', unavailable)
    review = chat(c, 'Yes')
    assert 'service unavailable' in review.reply
    old = ref(c)
    assert 'service unavailable' in chat(c, 'Use these rules').reply
    assert ref(c) == old and h.load('p', H.QUALIFICATION) is None
    monkeypatch.setattr(verifier, 'handle', original)
    assert not chat(c, 'Use these rules').needs_input
    assert len(handler(c).provider.calls) == 2


@pytest.mark.parametrize('change', ['conversation', 'model', 'rules', 'delete'])
def test_concurrent_changes_preserved_during_generation(tmp_path, monkeypatch, change):
    c, h, _ = coordinator(tmp_path)
    chat(c, 'Propose qualification rules')
    old = ref(c)
    provider = handler(c).provider
    generate = provider.generate_json
    def racing(**kwargs):
        if change == 'conversation':
            p = c.store.get('u', 'p'); r = conversation_ref(p); r.status = 'paused'; set_conversation_ref(p, r); c.store.save(p)
        elif change == 'delete':
            c.store.delete('u', 'p')
        else:
            h.save('p', H.EFLINT if change == 'model' else H.QUALIFICATION, 'newer artifact')
        return generate(**kwargs)
    monkeypatch.setattr(provider, 'generate_json', racing)
    result = chat(c, 'Yes')
    assert result.needs_input and not result.agent_result
    if change == 'delete':
        assert c._load('u', 'p') is None
    else:
        assert ref(c).revision_id == old.revision_id
        assert h.load('p', H.QUALIFICATION) == ('newer artifact' if change == 'rules' else None)


def test_two_concurrent_answers_do_not_overwrite_each_other(tmp_path, monkeypatch):
    c, _, _ = coordinator(tmp_path)
    chat(c, 'Propose qualification rules')
    provider = script(c, question('Who performs finish?'), question('When does finish happen?'))
    barrier = threading.Barrier(2)
    original = provider.generate_json
    def concurrent(**kwargs):
        barrier.wait(timeout=5)
        return original(**kwargs)
    monkeypatch.setattr(provider, 'generate_json', concurrent)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda text: chat(c, text), ['first answer', 'second answer']))
    assert sum(bool(r.agent_result) for r in results) == 1
    winner = next(r for r in results if r.agent_result)
    assert ref(c).revision_id == winner.agent_result.artifacts_ref


@pytest.mark.parametrize('change', ['conversation', 'rules', 'state'])
def test_concurrent_changes_preserved_during_approval(tmp_path, monkeypatch, change):
    c, h, verifier = coordinator(tmp_path)
    chat(c, 'Propose qualification rules')
    chat(c, 'Yes')
    original = verifier.handle
    def racing(request):
        if change == 'rules':
            h.save('p', H.QUALIFICATION, 'manual rules')
        else:
            p = c.store.get('u', 'p')
            if change == 'conversation':
                r = conversation_ref(p); r.status = 'cancelled'; set_conversation_ref(p, r)
            else:
                p.state = 'RETIRED'
            c.store.save(p)
        return original(request)
    monkeypatch.setattr(verifier, 'handle', racing)
    result = chat(c, 'yes, use these rules')
    assert result.needs_input and 'changed' in result.reply
    assert h.load('p', H.QUALIFICATION) == ('manual rules' if change == 'rules' else None)


@pytest.mark.parametrize('bad', ['first_review', 'deferred_rule', 'coverage', 'empty'])
def test_agent_enforces_first_question_omissions_and_coverage(tmp_path, bad):
    provider = ScriptedLLMProvider({'qualification_conversation': question()})
    verifier = Verifier()
    agent = QualificationProposer(provider, verifier, tmp_path / 'runs')
    def call(previous=None):
        return agent.handle(AgentRequest(intent='converse_qualification', project_id='p',
            payload=dict(inputs=INPUTS, message='Yes', previous_revision_id=previous)))
    if bad == 'first_review':
        provider.register('qualification_conversation', review_turn())
        assert not call().ok
    else:
        first = call()
        turn = review_turn()
        if bad == 'deferred_rule':
            turn['deferred_mappings'] = [dict(transitions=['finish'], reason='Unknown meaning')]
        elif bad == 'coverage':
            turn['draft']['coverage'] = []
        else:
            turn['draft']['rules'] = []
            turn['draft']['coverage'][0]['disposition'] = 'unmapped'
        provider.register('qualification_conversation', turn)
        result = call(first.artifacts_ref)
        if bad == 'empty':
            assert result.ok and not result.output['proposal']['validation']['valid']
        else:
            assert not result.ok
    assert not verifier.calls
