"""UI model imports persist without AI calls and invalidate dependent artifacts."""
import pytest

from agents.contract import AgentRegistry
from agents.coordinator import handoff as H
from agents.coordinator.commands.qualification import conversation_ref
from agents.coordinator.coordinator import Coordinator
from agents.coordinator.projects.json_store import JsonProjectStore
from agents.coordinator.state.machine import StateMachine
from agents.paths import PROJECT_STATES_CONFIG

from .petri_net_generator._samples import MINIMAL as BPMN


EFLINT = 'Fact recorded Identified by String.\nEvent register Holds when True.\n'
PN = 'place ready = 1\nplace done\ntransition finish: ready -> done\n'
PNML = ('<pnml><net id="n"><page id="page">'
        '<place id="ready"/><place id="done"/><transition id="finish"/>'
        '<arc id="a" source="ready" target="finish"/>'
        '<arc id="b" source="finish" target="done"/>'
        '</page></net></pnml>\n')


@pytest.fixture
def coord(tmp_path):
    class NeverClassify:
        def classify(self, *args, **kwargs):
            raise AssertionError('UI imports must not use AI routing')

    c = Coordinator(registry=AgentRegistry({}, {}), store=JsonProjectStore(tmp_path / 'projects'),
                    handoff=H.ModelHandoff(tmp_path / 'handoff'), classifier=NeverClassify(),
                    machine=StateMachine.from_config(PROJECT_STATES_CONFIG))
    c._create_project('u', 'Existing models', 'A clerk registers a case.')
    return c


def project(c):
    return c.store.get('u', c.store.list('u')[0].id)


def save(c, kind, source):
    return c.import_artifact('u', project(c).id, kind, source)


@pytest.mark.parametrize('kind,filename,source', [
    ('eflint', H.EFLINT, EFLINT), ('petri_net', H.PETRI_NET_TEXT, PN),
    ('petri_net', H.PNML, PNML), ('bpmn', H.BPMN, BPMN),
])
def test_imports_are_saved_without_agent_calls_and_survive_reopening(coord, kind, filename, source):
    response = save(coord, kind, source)
    assert not response.needs_input, response.reply
    assert response.agent_result is None and response.state == 'MODEL_IN_PROGRESS'
    p = project(coord)
    assert H.ModelHandoff(coord.handoff.root).load(p.id, filename) == source.rstrip() + '\n'
    assert p.history[-1].intent == 'import_artifact' and filename in p.history[-1].summary
    assert not p.runs
    assert coord.project_artifacts(p)[kind] == filename


@pytest.mark.parametrize('kind,source,expected', [
    ('eflint', '   ', 'Choose a model file'),
    ('eflint', '```eflint\n' + EFLINT + '```', 'without Markdown'),
    ('petri_net', 'not a net', 'place and transition'),
    ('petri_net', '<pnml>', 'well-formed XML'),
    ('petri_net', '<pnml/>', 'containing a net'),
    ('bpmn', PNML, 'BPMN 2.0 definitions'),
    ('bpmn', '<definitions><process/></definitions>', 'BPMN model namespace'),
    ('bpmn', BPMN.replace('</process>', ''), 'well-formed XML'),
    ('petri_net', '<!DOCTYPE pnml [<!ENTITY x "test">]>' + PNML, 'without DTD'),
    ('bpmn', BPMN + BPMN, 'well-formed XML'),
    ('../spec.eflint', EFLINT, 'Choose eFLINT'),
])
def test_bad_import_preserves_existing_artifacts_and_state(coord, kind, source, expected):
    p = project(coord)
    coord.handoff.save(p.id, H.EFLINT, EFLINT)
    coord.handoff.save(p.id, H.PNML, PNML)
    before = coord.handoff.snapshot(p.id)
    response = save(coord, kind, source)
    assert response.needs_input and expected in response.reply
    assert coord.handoff.snapshot(p.id) == before and project(coord) == p


def test_missing_other_users_retired_projects_and_disabled_storage(coord):
    p = project(coord)
    for user, pid in [('u', None), ('u', 'missing'), ('other', p.id)]:
        response = coord.import_artifact(user, pid, 'eflint', EFLINT)
        assert response.needs_input and response.project is None
    assert coord.handoff.load(p.id, H.EFLINT) is None
    p.state = 'RETIRED'
    coord.store.save(p)
    assert 'retired' in save(coord, 'eflint', EFLINT).reply
    assert coord.handoff.load(p.id, H.EFLINT) is None
    coord.handoff = None
    assert 'unavailable' in save(coord, 'eflint', EFLINT).reply


@pytest.mark.parametrize('kind,source,filename', [
    ('eflint', EFLINT, H.EFLINT), ('petri_net', PNML, H.PNML),
    ('petri_net', PN, H.PETRI_NET_TEXT), ('bpmn', BPMN, H.BPMN),
])
def test_replacement_invalidates_verification_and_preserves_unrelated_models(coord, kind, source, filename):
    p = project(coord)
    p.state = 'VERIFIED'
    coord.store.save(p)
    for name in (H.BPMN, H.EFLINT, H.PNML, H.PETRI_NET_TEXT, H.QUALIFICATION, H.PROPERTIES_RESULT):
        coord.handoff.save(p.id, name, 'old ' + name)
    response = save(coord, kind, source)
    assert response.state == 'MODEL_IN_PROGRESS' and not response.needs_input
    assert coord.handoff.load(p.id, filename) == source.rstrip() + '\n'
    assert coord.handoff.load(p.id, H.QUALIFICATION) == 'old ' + H.QUALIFICATION
    assert coord.handoff.load(p.id, H.QUALIFICATION_STALE)
    if filename == H.BPMN:
        assert coord.handoff.load(p.id, H.PNML) is None
        assert coord.handoff.load(p.id, H.PETRI_NET_TEXT) is None
    else:
        assert coord.handoff.load(p.id, H.BPMN) == 'old ' + H.BPMN
    if filename == H.EFLINT:
        assert coord.handoff.load(p.id, H.PROPERTIES_RESULT) is None
        assert coord.handoff.load(p.id, H.PNML) == 'old ' + H.PNML
    else:
        assert coord.handoff.load(p.id, H.EFLINT) == 'old ' + H.EFLINT
    if filename in (H.PNML, H.PETRI_NET_TEXT):
        alternate = H.PETRI_NET_TEXT if filename == H.PNML else H.PNML
        assert coord.handoff.load(p.id, alternate) is None


def test_identical_import_preserves_verification_and_derived_models(coord):
    save(coord, 'bpmn', BPMN)
    p = project(coord)
    p.state = 'VERIFIED'
    coord.store.save(p)
    coord.handoff.save(p.id, H.PNML, PNML)
    before = coord.handoff.snapshot(p.id)
    response = save(coord, 'bpmn', BPMN)
    assert not response.needs_input and 'already saved' in response.reply
    assert response.state == 'VERIFIED' and project(coord) == p
    assert coord.handoff.snapshot(p.id) == before


def test_imported_models_feed_qualification_and_changes_pause_it(tmp_path):
    from .qualification_proposer.test_proposals import coordinator, question

    c, handoff, verifier = coordinator(tmp_path)
    provider = c.registry.get('qualification_proposer')._handler.provider
    provider._queues.clear()
    provider.register('qualification_conversation', [question(), question()])
    handoff.discard('p', H.EFLINT)
    handoff.discard('p', H.PETRI_NET_TEXT)
    for kind, source in [('eflint', EFLINT), ('petri_net', PN)]:
        assert not c.import_artifact('u', 'p', kind, source).needs_input
    def chat(text):
        return c.handle_message('u', text, project_id='p')
    response = chat('Propose qualification rules')
    assert response.agent_result.ok, response.reply
    inputs = response.agent_result.output['inputs']
    assert inputs['normative']['source'] == EFLINT and inputs['physical']['source'] == PN
    changed = EFLINT + 'Fact other Identified by String.\n'
    assert not c.import_artifact('u', 'p', 'eflint', changed).needs_input
    assert conversation_ref(c.store.get('u', 'p')).status == 'paused'
    assert len(provider.calls) == 1 and not verifier.calls
    assert 'stale' in chat('Resume qualification conversation').reply
    fresh = chat('Start over')
    assert fresh.agent_result.ok, fresh.reply
    assert fresh.agent_result.output['inputs']['normative']['source'] == changed


def test_http_import_and_model_presence(coord, monkeypatch):
    import agents.coordinator.service as svc
    from fastapi.testclient import TestClient

    monkeypatch.setattr(svc, '_coordinator', coord)
    p = project(coord)
    endpoint = f'/coordinator/projects/{p.id}/artifacts'
    with TestClient(svc.app) as client:
        for kind, content in [('eflint', EFLINT), ('petri_net', PN), ('bpmn', BPMN)]:
            response = client.post(endpoint, params={'user_id': 'u'}, json={'kind': kind, 'source': content})
            assert response.status_code == 200 and response.json()['agent_result'] is None
        detail = client.get(f'/coordinator/projects/{p.id}', params={'user_id': 'u'}).json()
        assert detail['artifacts'] == {'eflint': H.EFLINT, 'petri_net': None, 'bpmn': H.BPMN}
        before = coord.handoff.snapshot(p.id)
        assert client.post(endpoint, params={'user_id': 'u'}, json={'kind': 'bpmn', 'source': '<bad>'}).status_code == 400
        assert client.post(endpoint, params={'user_id': 'other'}, json={'kind': 'eflint', 'source': EFLINT}).status_code == 404
        assert client.post(endpoint, params={'user_id': 'u'}, json={'kind': '../x', 'source': EFLINT}).status_code == 422
        assert client.post(endpoint, params={'user_id': '..'}, json={'kind': 'eflint', 'source': EFLINT}).status_code == 400
        assert coord.handoff.snapshot(p.id) == before
