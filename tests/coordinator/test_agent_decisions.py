"""A3/A4: the owning agent decides whether a proposal is acceptable; the coordinator decides
whether it is current from its own values; the configured verifier is injected, never built."""
import copy
import json

import pytest

from agents.contract import AgentHandler, AgentManifest, AgentRegistry, AgentRequest, AgentResult, InProcessAgent
from agents.coordinator import handoff as H
from agents.coordinator.coordinator import Coordinator
from agents.eflint_property_author import agent as property_agent
from agents.qualification_proposer import agent as qualification_agent
from agents.text_to_bpmn.pipeline.llm.mock import ScriptedLLMProvider
from tests.eflint_property_author.test_properties import DRAFT, MODEL, chat, coordinator as property_coordinator
from tests.qualification_proposer.test_proposals import INPUTS, coordinator as qualification_coordinator, review


def intents_sent_to(c, name):
    """Record the intents the coordinator sends to one agent from now on."""
    sent, agent = [], c.registry.get(name)
    original = agent.invoke
    agent.invoke = lambda request: sent.append(request.intent) or original(request)
    return sent


class RemoteVerifier(AgentHandler):
    def __init__(self):
        self.operations = []

    def manifest(self):
        return AgentManifest(name='eflint_verifier')

    def handle(self, request):
        self.operations.append(request.payload['operation'])
        return AgentResult(agent='eflint_verifier', intent=request.intent, output={'verdict': 'passed'})


def test_coordinator_record_hash_matches_existing_records():
    # Saved accepted rules, property approvals and conversation snapshots keep matching.
    for value in ('Sequence finish Qualify as register.', {'inputs': {'requirements': 'ü'}, 'ltl': 'L'},
                  ('model.bpmn', None, 'spec')):
        assert H.record_hash(value) == qualification_agent.fingerprint(value) == property_agent.fingerprint(value)


def test_property_acceptance_is_decided_by_the_agent_on_the_exact_text(tmp_path):
    c, author, _, provider_calls = property_coordinator(tmp_path)
    pid = chat(c, 'Propose eFLINT properties: Flag stays set').agent_result.artifacts_ref
    records, drafted = {p.name for p in author.root().iterdir()}, len(provider_calls)
    sent = intents_sent_to(c, 'eflint_property_author')
    accepted = chat(c, 'Accept eFLINT properties ' + pid)
    assert accepted.agent_result.ok, accepted.reply
    assert sent.count('assess_eflint_properties') == 1 and 'validate_eflint_properties' not in sent
    assert len(provider_calls) == drafted and {p.name for p in author.root().iterdir()} == records
    assert c.handoff.load('p', H.PROPERTIES_LTL) == author.load(pid, 'p')['ltl']


def test_render_mismatch_still_blocks_property_acceptance(tmp_path):
    c, author, *_ = property_coordinator(tmp_path)
    pid = chat(c, 'Propose eFLINT properties: Flag stays set').agent_result.artifacts_ref
    path = author.root() / pid / 'proposal.json'
    record = json.loads(path.read_text(encoding='utf-8'))
    record['ltl'] += '\n// edited outside the renderer'
    path.write_text(json.dumps(record), encoding='utf-8')
    response = chat(c, 'Accept eFLINT properties ' + pid)
    assert response.needs_input and 'rendered property text differs' in response.reply
    assert c.handoff.load('p', H.PROPERTIES_ACCEPTED) is None


def test_qualification_acceptance_validates_the_stored_rules_once_without_drafting(tmp_path):
    c, h, _ = qualification_coordinator(tmp_path)
    pid = review(c).agent_result.artifacts_ref
    handler = c.registry.get('qualification_proposer')._handler
    drafted = len(handler.provider.calls)
    sent = intents_sent_to(c, 'qualification_proposer')
    accepted = c.handle_message('u', 'Accept qualification proposal ' + pid, project_id='p')
    assert not accepted.needs_input, accepted.reply
    assert sent.count('validate_qualification') == 1
    assert not {'propose_qualification', 'repair_qualification', 'converse_qualification'} & set(sent)
    assert len(handler.provider.calls) == drafted
    assert h.load('p', H.QUALIFICATION) == handler.load(pid, 'p')['rules_qr']


def test_currency_is_decided_locally_without_agent_calls(tmp_path):
    c, h, _ = qualification_coordinator(tmp_path)
    pid = review(c).agent_result.artifacts_ref
    project = c.store.get('u', 'p')
    conversation = c.qualification_chat._conversation_result(project).output
    sent = intents_sent_to(c, 'qualification_proposer')
    assert c.qualification_chat._check_conversation_inputs(project, conversation) is None  # current: no error
    assert sent == []
    c.handle_message('u', 'Accept qualification proposal ' + pid, project_id='p')
    project = c.store.get('u', 'p')
    sent.clear()
    assert not c.qualification._qualification_stale(project)
    assert sent == []
    # Changed models are still detected with the qualification agent unavailable.
    offline = Coordinator(registry=AgentRegistry({}, {}, {}), store=c.store, handoff=c.handoff, machine=c.machine)
    assert not offline.qualification._qualification_stale(project)
    h.save('p', H.EFLINT, h.load('p', H.EFLINT) + '\nFact extra.')  # no stale marker: only the inputs differ
    assert offline.qualification._qualification_stale(offline.store.get('u', 'p'))


def test_property_currency_compares_the_supplied_specification(tmp_path):
    c, author, *_ = property_coordinator(tmp_path)
    pid = chat(c, 'Propose eFLINT properties: Flag stays set').agent_result.artifacts_ref
    record, project = author.load(pid, 'p'), c.store.get('u', 'p')
    sent = intents_sent_to(c, 'eflint_property_author')
    assert c.properties._property_matches(project, record) and sent == []
    c.handoff.save('p', H.EFLINT, 'Fact other Identified by String.')
    assert not c.properties._property_matches(project, record)


def test_authoring_agents_validate_only_through_the_injected_verifier(tmp_path, monkeypatch):
    from agents.eflint_verifier.agent import EflintVerifierHandler
    monkeypatch.setattr(EflintVerifierHandler, 'handle', lambda *a: pytest.fail('a local verifier was used'))
    remote = RemoteVerifier()
    registry = AgentRegistry({'eflint_verifier': InProcessAgent(remote)}, {'verify_eflint': 'eflint_verifier'})
    provider = ScriptedLLMProvider({'eflint_property_draft': copy.deepcopy(DRAFT)})
    author = property_agent.EflintPropertyAuthor(provider, registry.client('verify_eflint'), tmp_path / 'runs')
    proposed = author.handle(AgentRequest(intent='propose_eflint_properties', project_id='p',
                                          payload={'inputs': {'model': MODEL, 'requirements': 'Flag stays set'}}))
    assert proposed.output['validation']['valid'] and remote.operations == ['validate']
    record = {'rules_qr': 'Sequence finish Qualify as register.', 'inputs': INPUTS}
    assert qualification_agent.QualificationProposer(verifier=registry.client('verify_eflint')).validate(record)['valid']
    assert remote.operations == ['validate', 'validate']
    # Without a configured verifier, validation fails explicitly instead of falling back.
    for verifier in (None, AgentRegistry({}, {}, {}).client('verify_eflint')):
        result = qualification_agent.QualificationProposer(verifier=verifier).validate(record)
        assert not result['valid'] and 'No agent is configured for verify_eflint' in result['error']


def test_factory_injects_the_registry_verifier(tmp_path, monkeypatch):
    monkeypatch.delenv('ANTHROPIC_API_KEY', raising=False)
    monkeypatch.delenv('OPENAI_API_KEY', raising=False)
    monkeypatch.setattr('agents.coordinator.factory.load_dotenv', lambda: None)
    from agents.coordinator.factory import build_coordinator
    from agents.coordinator.projects.json_store import JsonProjectStore
    coord = build_coordinator(store=JsonProjectStore(tmp_path))
    remote = RemoteVerifier()
    coord.registry._agents['eflint_verifier'] = InProcessAgent(remote)  # resolved when called
    for name in ('qualification_proposer', 'eflint_property_author'):
        verifier = coord.registry.get(name)._handler.verifier
        assert verifier(AgentRequest(intent='verify_eflint', payload={'operation': 'validate'})).ok
    assert remote.operations == ['validate', 'validate']


@pytest.mark.parametrize('interpretation', [None, 3, {'text': 'x'}])
def test_malformed_draft_field_is_reported_not_raised(tmp_path, interpretation):
    # The coordinator renders the agent's stored draft; a non-text field must read as an invalid
    # structure (as before A3), not fail the request.
    draft = copy.deepcopy(DRAFT)
    draft['properties'][0]['interpretation'] = interpretation
    c, *_ = property_coordinator(tmp_path, draft)
    proposed = chat(c, 'Propose eFLINT properties: Flag stays set')
    assert 'The generated structure is invalid' in proposed.reply
    shown = chat(c, 'Show eFLINT properties ' + proposed.agent_result.artifacts_ref)
    assert 'The generated structure is invalid' in shown.reply
