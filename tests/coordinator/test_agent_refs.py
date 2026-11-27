"""A6/A7: agent references are stored as agent-keyed fields, saved projects keep loading, and
acceptance takes a proposal ID rather than a reworded chat sentence."""
import json

import pytest
from pydantic import TypeAdapter

from agents.coordinator import handoff as H
from agents.coordinator.commands import qualification as Q
from agents.coordinator.commands.properties import latest_property_proposal
from agents.coordinator.projects.json_store import JsonProjectStore
from agents.coordinator.projects.models import Project
from agents.coordinator.workbench import WorkbenchAction, project_view
from tests.eflint_property_author.test_properties import chat, coordinator as property_coordinator
from tests.qualification_proposer.test_proposals import coordinator as qualification_coordinator, review

LEGACY = {  # a project as 8731cf4 saved it
    'id': 'p', 'user_id': 'u', 'name': 'Legacy', 'description': 'desc', 'legal_text': '', 'state': 'MODEL_IN_PROGRESS',
    'latest_property_proposal': 'prop1', 'runs': ['run1', 'qp1'], 'tags': [],
    'qualification_conversation': {'revision_id': 'qp1', 'status': 'paused', 'proposal_id': 'qp1',
                                   'artifacts_fingerprint': 'abc'},
    'history': [{'intent': 'propose_qualification', 'agent': 'qualification_proposer', 'summary': 'Qualification proposal qp1'},
                {'intent': 'repair_qualification', 'agent': 'qualification_proposer', 'summary': 'Qualification proposal gone'}],
}


def test_saved_projects_load_into_agent_refs_and_save_without_the_old_fields(tmp_path):
    store = JsonProjectStore(tmp_path)
    path = tmp_path / 'u' / 'p.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(LEGACY), encoding='utf-8')
    project = store.get('u', 'p')
    assert Q.conversation_ref(project).status == 'paused'
    assert Q.latest_proposal(project) == 'qp1'  # history recovery skips IDs that are not the project's runs
    assert latest_property_proposal(project) == 'prop1'
    store.save(project)
    saved = json.loads(path.read_text(encoding='utf-8'))
    assert 'qualification_conversation' not in saved and 'latest_property_proposal' not in saved
    assert store.get('u', 'p').agent_refs == project.agent_refs


def test_reading_references_never_adds_entries():
    project = Project(id='p', user_id='u', name='New', state='INTENT_CAPTURED')
    assert Q.conversation_ref(project) is None and Q.latest_proposal(project) is None
    assert latest_property_proposal(project) is None and project.agent_refs == {}


def test_references_are_recorded_when_results_arrive(tmp_path):
    c, h, _ = qualification_coordinator(tmp_path)
    proposal_id = review(c).agent_result.artifacts_ref
    project = c.store.get('u', 'p')
    assert Q.latest_proposal(project) == proposal_id and Q.conversation_ref(project).proposal_id == proposal_id
    view = project_view(project)
    assert view['qualification_conversation']['proposal_id'] == proposal_id and 'agent_refs' in view

    c2, *_ = property_coordinator(tmp_path / 'properties')
    pid = chat(c2, 'Propose eFLINT properties: Flag stays set').agent_result.artifacts_ref
    assert latest_property_proposal(c2.store.get('u', 'p')) == pid
    assert c2.workbench('u', 'p')['project']['latest_property_proposal'] == pid


@pytest.mark.parametrize('entrypoint', ['chat approval', 'workbench'])
def test_acceptance_does_not_depend_on_message_wording(tmp_path, monkeypatch, entrypoint):
    c, h, _ = qualification_coordinator(tmp_path)
    proposal_id = review(c).agent_result.artifacts_ref
    monkeypatch.setattr(Q, 'COMMAND', type('Never', (), {'match': staticmethod(lambda text: None)})())
    if entrypoint == 'chat approval':
        response = c.handle_message('u', 'yes, use these rules', project_id='p')
    else:
        action = TypeAdapter(WorkbenchAction).validate_python(
            {'action': 'qualification', 'command': 'accept', 'proposal_id': proposal_id})
        response = c.typed_action('u', 'p', action)
    assert not response.needs_input, response.reply
    accepted = json.loads(h.load('p', 'qualification-accepted.json'))
    assert accepted['proposal_id'] == proposal_id and h.load('p', H.QUALIFICATION)


def test_classified_property_request_is_not_rebuilt_into_a_command(tmp_path, monkeypatch):
    # Second review (A7): the classified intent calls the operation with its prose, attachment
    # and bound directly; the typed command parser is never consulted.
    from agents.coordinator.commands import properties as P
    c, *_ = property_coordinator(tmp_path)
    monkeypatch.setattr(P, 'COMMAND', type('Never', (), {'match': staticmethod(lambda text: None)})())
    spec = 'Fact flag Identified by String.\n+flag("set").\n// attached for this request\n'
    response = c.handle_message('u', 'Check that the flag always holds in eFLINT within 12 steps\n'
                                     f'```eflint\n{spec}```', project_id='p')
    assert response.intent == 'propose_eflint_properties' and response.agent_result.ok, response.reply
    inputs = response.agent_result.output['inputs']
    assert inputs['requirements'] == 'Check that the flag always holds in eFLINT within 12 steps'
    assert inputs['options']['max_states'] == 12
    assert c.handoff.load('p', H.EFLINT) == spec


def test_pending_proposal_falls_back_when_the_latest_cannot_be_shown(tmp_path):
    # Second review: as before agent_refs, an older saved proposal is still reported.
    c, *_ = qualification_coordinator(tmp_path)
    proposal_id = review(c).agent_result.artifacts_ref
    project = c.store.get('u', 'p')
    project.runs.append('removed-run')
    Q.set_latest_proposal(project, 'removed-run')
    c.store.save(project)
    project = c.store.get('u', 'p')
    assert Q.recent_proposals(project)[:2] == ['removed-run', proposal_id]
    reply = c.qualification._pending_qualification_reply(project)
    assert reply and reply.startswith('Qualification proposal ' + proposal_id + ' is saved')


def test_legacy_history_recovers_recent_proposals_newest_first():
    entries = [{'intent': 'propose_qualification', 'agent': 'qualification_proposer',
                'summary': 'Qualification proposal ' + run} for run in ('q1', 'q2', 'q3')]
    project = Project.model_validate({'id': 'p', 'user_id': 'u', 'name': 'Legacy', 'state': 'VERIFIED',
                                      'runs': ['q1', 'q2', 'q3'], 'history': entries})
    assert Q.latest_proposal(project) == 'q3' and Q.recent_proposals(project) == ['q3', 'q2', 'q1']


def test_classified_resume_without_a_conversation_says_so(tmp_path):
    c, *_ = property_coordinator(tmp_path)
    response = c.qualification_chat.resume('u', 'p')
    assert response.needs_input and 'no unfinished qualification conversation' in response.reply
