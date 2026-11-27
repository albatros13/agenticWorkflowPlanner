"""A4/A5: both authoring agents run as HTTP services whose verifier is configured remotely.

HttpAgent clients are pointed at in-process ASGI apps (Starlette's TestClient), so the exact HTTP
code paths run without sockets. The local verifier handler fails the test if it is ever used.
"""
import copy
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from agents.contract import AgentHandler, AgentManifest, AgentRegistry, AgentRequest, AgentResult, HttpAgent
from agents.contract.service import make_agent_app
from agents.text_to_bpmn.pipeline.llm.mock import ScriptedLLMProvider
from tests.eflint_property_author.test_properties import DRAFT as PROPERTY_DRAFT, MODEL
from tests.qualification_proposer.test_proposals import DRAFT as QUALIFICATION_DRAFT, INPUTS


class RemoteVerifier(AgentHandler):
    def __init__(self):
        self.operations = []

    def manifest(self):
        return AgentManifest(name='eflint_verifier')

    def handle(self, request):
        self.operations.append(request.payload['operation'])
        return AgentResult(agent='eflint_verifier', intent=request.intent, output={'verdict': 'passed'})


class Unreachable:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, *args, **kwargs):
        raise httpx.ConnectError('connection refused')


@pytest.fixture
def network(tmp_path, monkeypatch):
    """Route HttpAgent calls to in-process apps; the verifier is configured as an HTTP service."""
    from agents.eflint_verifier.agent import EflintVerifierHandler
    monkeypatch.setattr(EflintVerifierHandler, 'handle', lambda *a, **k: pytest.fail('the local verifier was used'))
    monkeypatch.setenv('QUALIFICATION_RUNS_DIR', str(tmp_path / 'qualification'))
    monkeypatch.setenv('EFLINT_PROPERTIES_RUNS_DIR', str(tmp_path / 'properties'))
    verifier = RemoteVerifier()
    apps, down = {'http://verifier': make_agent_app('remote verifier', lambda: verifier)}, set()

    def client(agent):
        return Unreachable() if agent.base_url in down else TestClient(apps[agent.base_url], base_url=agent.base_url)

    monkeypatch.setattr(HttpAgent, '_client', client)
    config = tmp_path / 'agents.json'
    config.write_text(json.dumps({'agents': [{'name': 'eflint_verifier', 'transport': 'http', 'base_url': 'http://verifier',
                                              'intents': ['verify_eflint']}]}), encoding='utf-8')
    return config, apps, down, verifier


def test_property_author_service_validates_only_through_the_remote_verifier(network):
    from agents.eflint_property_author import service
    config, apps, down, verifier = network
    apps['http://author'] = service.create_app(config)
    author = HttpAgent('eflint_property_author', 'http://author')
    assert author.manifest().serves('assess_eflint_properties')
    manual = AgentRequest(intent='manual_eflint_properties', project_id='p', payload={
        'inputs': {'model': MODEL, 'requirements': 'Flag stays set'}, 'source': 'Property flag Where True.'})
    proposed = author.invoke(manual)
    assert proposed.ok and proposed.output['validation']['valid'] and verifier.operations == ['validate']
    assessed = author.invoke(AgentRequest(intent='assess_eflint_properties', project_id='p',
                                          payload={'proposal_id': proposed.artifacts_ref}))
    assert assessed.output['acceptable'] and verifier.operations == ['validate', 'validate']
    down.add('http://verifier')
    unavailable = author.invoke(manual)
    assert unavailable.ok and not unavailable.output['validation']['valid']
    assert 'ConnectError' in unavailable.output['validation']['error'] and len(verifier.operations) == 2


def test_qualification_proposer_service_validates_only_through_the_remote_verifier(network, monkeypatch):
    from agents.qualification_proposer import service
    config, apps, down, verifier = network
    monkeypatch.setattr('agents.qualification_proposer.agent.default_provider',
                        lambda: ScriptedLLMProvider({'qualification_draft': copy.deepcopy(QUALIFICATION_DRAFT)}))
    apps['http://proposer'] = service.create_app(config)
    proposer = HttpAgent('qualification_proposer', 'http://proposer')
    request = AgentRequest(intent='propose_qualification', project_id='p', payload={'inputs': INPUTS})
    proposed = proposer.invoke(request)
    assert proposed.ok and proposed.output['validation']['valid'] and verifier.operations == ['validate']
    down.add('http://verifier')
    unavailable = proposer.invoke(request)
    assert unavailable.ok and not unavailable.output['validation']['valid']
    assert 'ConnectError' in unavailable.output['validation']['error'] and len(verifier.operations) == 1


def test_coordinator_accepts_through_a_remote_property_author(network, tmp_path, monkeypatch):
    from agents.coordinator.coordinator import Coordinator
    from agents.coordinator.handoff import ModelHandoff, PROPERTIES_LTL
    from agents.coordinator.projects.json_store import JsonProjectStore
    from agents.coordinator.projects.models import Project
    from agents.coordinator.state.machine import StateMachine
    from agents.eflint_property_author import service
    from agents.eflint_property_author.agent import INTENTS
    from agents.paths import PROJECT_STATES_CONFIG
    config, apps, down, verifier = network
    monkeypatch.setattr('agents.eflint_property_author.agent.default_provider',
                        lambda: ScriptedLLMProvider({'eflint_property_draft': copy.deepcopy(PROPERTY_DRAFT)}))
    apps['http://author'] = service.create_app(config)
    registry = AgentRegistry({'eflint_property_author': HttpAgent('eflint_property_author', 'http://author'),
                              'eflint_verifier': HttpAgent('eflint_verifier', 'http://verifier')},
                             {**{i: 'eflint_property_author' for i in INTENTS}, 'verify_eflint': 'eflint_verifier'})
    store, handoff = JsonProjectStore(tmp_path / 'projects'), ModelHandoff(tmp_path / 'handoff')
    store.create(Project(id='p', user_id='u', name='Remote', state='MODEL_IN_PROGRESS'))
    handoff.save('p', 'spec.eflint', MODEL['source'])
    c = Coordinator(registry=registry, store=store, handoff=handoff, machine=StateMachine.from_config(PROJECT_STATES_CONFIG))
    pid = c.handle_message('u', 'Propose eFLINT properties: Flag stays set', project_id='p').agent_result.artifacts_ref
    accepted = c.handle_message('u', 'Accept eFLINT properties ' + pid, project_id='p')
    assert accepted.agent_result.ok, accepted.reply
    assert handoff.load('p', PROPERTIES_LTL) and 'model-check' in verifier.operations
