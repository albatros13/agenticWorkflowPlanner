"""Storage-backed chat edits, using real pipelines and scripted providers."""
import copy
import json

import pytest

from agents.contract import AgentRegistry, InProcessAgent
from agents.coordinator import handoff as H
from agents.coordinator.coordinator import Coordinator
from agents.coordinator.intent import HeuristicIntentClassifier, LLMIntentClassifier, classify_edit
from agents.coordinator.projects.json_store import JsonProjectStore
from agents.coordinator.state.machine import StateMachine
from agents.paths import PROJECT_STATES_CONFIG
from agents.text_to_bpmn.agent import TextToBpmnHandler
from agents.text_to_bpmn.pipeline.llm.mock import ScriptedLLMProvider
from agents.text_to_eflint.agent import TextToEflintHandler
from agents.text_to_eflint.generation.prompts import TASK_DRAFT, TASK_REPAIR, TASK_REVISE
from ._bpmn_fixtures import TEXT as PROCESS_TEXT, scripted_provider
from .text_to_eflint._eflint_samples import TEXT as REGULATION, spec


@pytest.fixture
def editing(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNS_DIR", str(tmp_path / "bpmn"))
    bpmn_provider = scripted_provider()
    eflint_provider = ScriptedLLMProvider({TASK_DRAFT: spec()})
    handlers = {"text_to_bpmn": TextToBpmnHandler(provider=bpmn_provider),
                "text_to_eflint": TextToEflintHandler(provider=eflint_provider, runs_dir=tmp_path / "eflint")}
    registry = AgentRegistry({name: InProcessAgent(handler) for name, handler in handlers.items()},
                             {"engineer_process": "text_to_bpmn", "generate_eflint": "text_to_eflint"})
    coord = Coordinator(registry=registry, store=JsonProjectStore(tmp_path / "projects"),
                        handoff=H.ModelHandoff(tmp_path / "handoff"),
                        machine=StateMachine.from_config(PROJECT_STATES_CONFIG))
    project = coord._create_project("u", "Case", "Receive and review an application.")
    project.state = "DESCRIPTION_DRAFTED"
    coord.store.save(project)
    return coord, project.id, bpmn_provider, eflint_provider


def chat(editing, text):
    coord, pid, *_ = editing
    return coord.handle_message("u", text, project_id=pid)


def generate_eflint(editing):
    response = chat(editing, "Generate eFLINT:\n" + REGULATION)
    assert response.agent_result.ok and not response.needs_input, response.reply
    return response


def verified(editing):
    coord, pid, *_ = editing
    project = coord.store.get("u", pid)
    project.state = "VERIFIED"
    coord.store.save(project)


@pytest.mark.parametrize("message,intent,instructions", [
    ("Change the eFLINT. It should allow repeat consent.", "generate_eflint", "It should allow repeat consent."),
    ("Please update the e-FLINT specification: rename purpose", "generate_eflint", "rename purpose"),
    ("Could you edit the BPMN: add review\nThen notify the applicant.", "engineer_process", "add review\nThen notify the applicant."),
    ("Revise the qualification rules: map finish to register", "repair_qualification", "map finish to register"),
])
def test_edit_routing(message, intent, instructions):
    result = HeuristicIntentClassifier().classify(message)
    assert result.intent == intent and result.slots["revision"]
    assert result.slots["change_instructions"] == instructions


def test_property_edit_is_not_treated_as_a_specification_edit():
    assert classify_edit("Change the eFLINT properties: require eventual approval") is None


def test_llm_routing_can_request_revision_without_rewriting_instructions(editing):
    generate_eflint(editing)
    coord, _, _, provider = editing
    provider.register(TASK_REVISE, spec(title="New title"))
    router = ScriptedLLMProvider({"intent_classification": {"intent": "generate_eflint", "revision": True}})
    coord.classifier = LLMIntentClassifier(router)
    message = "In the current specification, use New title as the title."
    assert not chat(editing, message).needs_input
    assert message in provider.calls[-1].prompt


def test_edit_preserves_code_instructions(editing):
    generate_eflint(editing)
    provider = editing[3]
    updated = spec()
    updated["facts"].append({"name": "reviewer", "identified_by": ["String"]})
    provider.register(TASK_REVISE, updated)
    instruction = "Add this declaration:\n```eflint\nFact reviewer Identified by String.\n```"
    response = chat(editing, "Change eFLINT: " + instruction)
    assert not response.needs_input, response.reply
    assert instruction in provider.calls[-1].prompt


def test_missing_empty_and_retired_requests_do_not_generate(editing):
    coord, pid, _, provider = editing
    assert chat(editing, "Change eFLINT: permit repeats").needs_input
    assert "Describe the change" in chat(editing, "Change the BPMN.").reply
    assert coord.handle_message("other", "Change eFLINT: permit repeats", project_id=pid).needs_input
    project = coord.store.get("u", pid)
    project.state = "RETIRED"
    coord.store.save(project)
    assert "retired" in chat(editing, "Change eFLINT: permit repeats").reply
    assert not provider.calls


def test_eflint_edits_load_current_context_and_preserve_previous_runs(editing, tmp_path):
    first = generate_eflint(editing)
    coord, pid, _, provider = editing
    before = coord.handoff.load(pid, H.EFLINT)
    original_run = tmp_path / "eflint" / first.agent_result.artifacts_ref
    original_spec = (original_run / "spec.json").read_bytes()
    # A newer unsuccessful generation must not become the base of an edit.
    provider.register(TASK_DRAFT, spec(acts=[{"name": "bad", "actor": "unknown"}]))
    provider.register(TASK_REPAIR, spec(acts=[{"name": "bad", "actor": "unknown"}]))
    assert chat(editing, "Generate eFLINT:\n" + REGULATION).needs_input
    verified(editing)
    coord.handoff.save(pid, H.QUALIFICATION, "existing rules")
    coord.handoff.save(pid, H.PNML, "existing net")
    updated = spec()
    updated["acts"][0].update(holds_when="True", source="user instruction",
                               source_quote="Allow giving consent repeatedly", explanation="Allow repeat consent")
    provider.register(TASK_REVISE, updated)
    response = chat(editing, "Change the eFLINT: Allow giving consent repeatedly")
    assert not response.needs_input, response.reply
    assert response.state == "MODEL_IN_PROGRESS"
    assert coord.handoff.load(pid, H.EFLINT) != before
    assert coord.handoff.load(pid, H.PNML) == "existing net"
    assert coord.handoff.load(pid, H.QUALIFICATION) == "existing rules"
    assert coord._qualification_stale(coord.store.get("u", pid))
    assert (original_run / "spec.json").read_bytes() == original_spec
    output = response.agent_result.output
    assert output["spec"]["scenarios"] == first.agent_result.output["spec"]["scenarios"]
    saved = json.loads((tmp_path / "eflint" / output["run_id"] / "input.json").read_text())
    assert saved["parent_run_id"] == first.agent_result.artifacts_ref
    assert saved["text"] == REGULATION
    assert saved["change_history"] == ["Allow giving consent repeatedly"]
    provider.register(TASK_REVISE, {**updated, "title": "Repeat consent"})
    again = chat(editing, "Change eFLINT: Use Repeat consent as the title")
    assert not again.needs_input, again.reply
    assert "Allow giving consent repeatedly" in provider.calls[-1].prompt
    assert '"holds_when":"True"' in provider.calls[-1].prompt.replace(" ", "")


def test_eflint_repair_keeps_edit_instructions_and_failed_edits_preserve_active(editing):
    generate_eflint(editing)
    coord, pid, _, provider = editing
    verified(editing)
    before = coord.handoff.snapshot(pid)
    invalid = spec(acts=[{"name": "bad", "actor": "unknown"}])
    provider.register(TASK_REVISE, invalid)
    provider.register(TASK_REPAIR, invalid)
    failed = chat(editing, "Change eFLINT: allow repeat consent")
    assert failed.needs_input and failed.state == "VERIFIED"
    assert coord.handoff.snapshot(pid) == before
    assert all("allow repeat consent" in call.prompt for call in provider.calls if call.task == TASK_REPAIR)
    provider.register(TASK_REPAIR, spec(title="Repaired edit"))
    assert not chat(editing, "Change eFLINT: use Repaired edit as title").needs_input


def test_missing_saved_context_does_not_regenerate(editing):
    coord, pid, _, provider = editing
    coord.handoff.save(pid, H.EFLINT, "Fact externally-supplied Identified by String.")
    response = chat(editing, "Change eFLINT: rename this fact")
    assert response.needs_input and "No saved generation run matches" in response.reply
    assert not provider.calls


def test_eflint_scenario_only_edit_is_saved_as_current_context(editing, tmp_path):
    generate_eflint(editing)
    coord, pid, _, provider = editing
    updated = spec()
    updated["scenarios"][0]["name"] = "Consent lifecycle"
    provider.register(TASK_REVISE, updated)
    response = chat(editing, "Change eFLINT: Rename the scenario to Consent lifecycle")
    assert not response.needs_input, response.reply
    run = tmp_path / "eflint" / response.agent_result.artifacts_ref
    assert json.loads((run / "spec.json").read_text())["scenarios"][0]["name"] == "Consent lifecycle"
    provider.register(TASK_REVISE, {**updated, "title": "Consent"})
    chat(editing, "Change eFLINT: Use Consent as the title")
    assert "Consent lifecycle" in provider.calls[-1].prompt


def process_draft(provider):
    return copy.deepcopy(provider._single["logic_interpretation"])


def test_bpmn_repeated_edits_preserve_source_ids_and_evidence(editing, tmp_path):
    first = chat(editing, PROCESS_TEXT)
    assert not first.needs_input, first.reply
    coord, pid, provider, _ = editing
    verified(editing)
    coord.handoff.save(pid, H.PNML, "old PNML")
    coord.handoff.save(pid, H.PETRI_NET_TEXT, "old textual net")
    coord.handoff.save(pid, H.QUALIFICATION, "old rules")
    draft = process_draft(provider)
    draft["elements"][3]["name"] = "Continue treatment and record outcome"
    provider.register("process_revision", draft)
    revised = chat(editing, "Change BPMN: Record the outcome when continuing treatment")
    assert not revised.needs_input, revised.reply
    assert revised.state == "MODEL_IN_PROGRESS"
    assert coord.handoff.load(pid, H.PNML) is None
    assert coord.handoff.load(pid, H.PETRI_NET_TEXT) is None
    assert coord._qualification_stale(coord.store.get("u", pid))
    assert "record outcome" in coord.handoff.load(pid, H.BPMN)
    original = tmp_path / "bpmn" / first.agent_result.artifacts_ref
    assert "record outcome" not in (original / "ir.json").read_text()
    saved_run = tmp_path / "bpmn" / revised.agent_result.artifacts_ref
    saved = json.loads((saved_run / "ir.json").read_text())["data"]
    assert saved["elements"][3]["id"] == "A2"
    assert saved["elements"][3]["evidence_refs"][-1].startswith("edit_")
    # Continue through a fresh coordinator with the same on-disk stores.
    reopened = Coordinator(registry=coord.registry, store=coord.store, handoff=coord.handoff,
                           machine=coord.machine)
    draft = saved
    draft["elements"][4]["name"] = "Return to specialist"
    provider.register("process_revision", draft)
    second = reopened.handle_message("u", "Change BPMN: Rename referral to Return to specialist", project_id=pid)
    assert not second.needs_input, second.reply
    assert "record outcome" in provider.calls[-1].prompt
    assert PROCESS_TEXT in provider.calls[-1].prompt
    assert "user-instruction" in (saved_run / "evidence.json").read_text()
    assert len([call for call in provider.calls if call.task == "evidence_extraction"]) == 1


def test_bpmn_uncertainty_notes_do_not_block_edits_or_next_base(editing):
    chat(editing, PROCESS_TEXT)
    coord, pid, provider, _ = editing
    draft = process_draft(provider)
    draft["uncertainties"] = ["Which reviewer should approve?"]
    draft["elements"][3]["status"] = "AMBIGUOUS"
    provider.register("process_revision", draft)
    revised = chat(editing, "Change BPMN: add review")
    assert not revised.needs_input, revised.reply
    assert "Which reviewer" not in revised.reply
    assert revised.agent_result.output["uncertainties"] == draft["uncertainties"]
    draft.pop("uncertainties")
    draft["elements"][3]["name"] = "Continue treatment and notify"
    provider.register("process_revision", draft)
    response = chat(editing, "Change BPMN: notify after continuation")
    assert not response.needs_input, response.reply
    assert "Which reviewer" in provider.calls[-1].prompt


def test_bpmn_adds_step_using_existing_process(editing):
    chat(editing, PROCESS_TEXT)
    _, _, provider, _ = editing
    draft = process_draft(provider)
    draft["elements"].append({"id": "R", "type": "Activity", "name": "Review outcome", "evidence_refs": ["E2"]})
    draft["relations"][4]["target"] = "R"
    draft["relations"].append({"id": "review_end", "type": "sequence", "source": "R", "target": "E"})
    provider.register("process_revision", draft)
    response = chat(editing, "Change BPMN: Add an outcome review after continuing treatment")
    assert not response.needs_input, response.reply
    assert response.agent_result.output["validation"]["connectivity_ok"]
    assert "Review outcome" in response.agent_result.output["bpmn_xml"]


def test_verification_cannot_verify_newer_inputs(editing, monkeypatch):
    from agents.contract import AgentResult
    generate_eflint(editing)
    coord, pid, _, _ = editing
    coord.handoff.save(pid, H.PETRI_NET_TEXT, "place ready = 1\ntransition finish: ready -> ready")
    coord.handoff.save(pid, H.QUALIFICATION, "Sequence finish Qualify as register.")
    project = coord.store.get("u", pid)
    project.state = "MODEL_READY_FOR_VERIFICATION"
    coord.store.save(project)
    # The coordinator checks availability before invoking, so register a verifier adapter.
    coord.registry._intent_map["verify_eflint"] = "text_to_eflint"

    def concurrent_verification(intent, payload, project):
        coord.handoff.save(pid, H.EFLINT, "newer specification")
        return AgentResult(agent="eflint_verifier", intent=intent,
                           output={"verdict": "passed", "operation": "compliance-check"})

    monkeypatch.setattr(coord, "_invoke", concurrent_verification)
    response = chat(editing, "Verify the process against eFLINT")
    assert response.needs_input and "earlier inputs" in response.reply
    assert coord.store.get("u", pid).state != "VERIFIED"


def test_edit_does_not_overwrite_concurrent_change(editing, monkeypatch):
    generate_eflint(editing)
    coord, pid, _, provider = editing
    provider.register(TASK_REVISE, spec(title="Candidate"))
    original = provider.generate_json

    def changing_provider(**kwargs):
        coord.handoff.save(pid, H.EFLINT, "newer specification")
        return original(**kwargs)

    monkeypatch.setattr(provider, "generate_json", changing_provider)
    response = chat(editing, "Change eFLINT: rename title Candidate")
    assert response.needs_input and "project changed" in response.reply
    assert coord.handoff.load(pid, H.EFLINT) == "newer specification"


def test_qualification_edits_use_saved_draft_then_active_proposal(tmp_path):
    from .qualification_proposer.test_proposals import coordinator, verification_coordinator
    coord, handoff, verifier = coordinator(tmp_path)
    coord = verification_coordinator(coord, verifier)
    first = coord.handle_message("u", "Propose qualification rules.", project_id="p")
    draft_id = first.agent_result.artifacts_ref
    edited = coord.handle_message("u", "Change qualification rules: Keep the completion event", project_id="p")
    assert edited.agent_result.ok, edited.reply
    assert edited.agent_result.output["parent_id"] == draft_id
    assert handoff.load("p", H.QUALIFICATION) is None
    coord.handle_message("u", "Accept qualification proposal " + draft_id, project_id="p")
    active = handoff.load("p", H.QUALIFICATION)
    # Use a repeatable provider after the fixture's two queued responses.
    handler = coord.registry.get("qualification_proposer")._handler
    from .qualification_proposer.test_proposals import DRAFT
    handler.provider.register("qualification_draft", copy.deepcopy(DRAFT))
    revised = coord.handle_message("u", "Update qualification rules: Explain the completion mapping", project_id="p")
    assert revised.agent_result.output["parent_id"] == draft_id
    assert handoff.load("p", H.QUALIFICATION) == active
    assert not revised.needs_input, revised.reply
    assert json.loads(handoff.load("p", "qualification-accepted.json"))["proposal_id"] == revised.agent_result.artifacts_ref


def test_fresh_qualification_acceptance_clears_edit_staleness(tmp_path):
    from .qualification_proposer.test_proposals import coordinator
    coord, handoff, _ = coordinator(tmp_path)
    proposed = coord.handle_message("u", "Propose qualification rules.", project_id="p")
    command = "Accept qualification proposal " + proposed.agent_result.artifacts_ref
    coord.handle_message("u", command, project_id="p")
    handoff.save("p", H.QUALIFICATION_STALE, "Reassess")
    accepted = coord.handle_message("u", command, project_id="p")
    assert "Accepted" in accepted.reply
    assert not coord._qualification_stale(coord.store.get("u", "p"))


@pytest.mark.parametrize('diagnostic', ['uncertainty', 'missing', 'validation'])
def test_bpmn_generation_and_edit_use_same_save_policy(editing, monkeypatch, diagnostic):
    _, _, provider, _ = editing
    draft = process_draft(provider)
    if diagnostic == 'uncertainty':
        draft['uncertainties'] = ['Source does not specify the submission method.']
    elif diagnostic == 'missing':
        draft['elements'][3]['status'] = 'MISSING'
    else:
        monkeypatch.setattr('agents.text_to_bpmn.agent.build_validation', lambda *_: {
            'bpmn_valid': False, 'bpmn_errors': ['Schema diagnostic'], 'dmn_valid': False,
            'connectivity_ok': False, 'connectivity_errors': ['Connectivity diagnostic']})
    provider.register('logic_interpretation', draft)
    generated = chat(editing, PROCESS_TEXT)
    assert not generated.needs_input, generated.reply
    draft = copy.deepcopy(draft)
    draft['elements'][3]['name'] = 'Continue and record outcome'
    provider.register('process_revision', draft)
    edited = chat(editing, 'Change BPMN: Record the outcome')
    assert not edited.needs_input, edited.reply
    assert edited.agent_result.output['validation'] == generated.agent_result.output['validation']
    assert 'passed' not in edited.reply


def test_bpmn_denial_email_reclassification_with_inherited_notes(editing, tmp_path):
    from agents.text_to_bpmn.pipeline.ingestion.chunker import SemanticChunker
    from agents.text_to_bpmn.pipeline.ingestion.markdown_loader import MarkdownLoader
    coord, pid, provider, _ = editing
    text = 'If a reimbursement request is denied, an email is sent to the employee.'
    chunk = SemanticChunker().chunk(MarkdownLoader().load_text(text, source_document='input.md', doc_id='input'))[0]
    provider.register('evidence_extraction', {'items': [
        {'id': 'E3', 'text': text, 'source_chunk_id': chunk.id}]})
    notes = ['The source does not specify how requests are submitted.',
             'Salary payment timing is unspecified.', 'Review is modelled as a separate activity.']
    draft = {'name': 'Denied reimbursement', 'elements': [
        {'id': 'S', 'type': 'Start', 'name': 'Request denied'},
        {'id': 'E_DENY_EMAIL', 'type': 'Message', 'name': 'Send denial email to employee', 'evidence_refs': ['E3']},
        {'id': 'E', 'type': 'End', 'name': 'Done'}], 'relations': [
        {'id': 'r1', 'type': 'sequence', 'source': 'S', 'target': 'E_DENY_EMAIL'},
        {'id': 'r2', 'type': 'sequence', 'source': 'E_DENY_EMAIL', 'target': 'E'}], 'uncertainties': notes}
    provider.register('logic_interpretation', draft)
    generated = chat(editing, text)
    assert not generated.needs_input, generated.reply
    original = tmp_path / 'bpmn' / generated.agent_result.artifacts_ref / 'ir.json'
    before = original.read_bytes()
    draft = copy.deepcopy(draft)
    draft['elements'][1]['type'] = 'Activity'
    draft['uncertainties'].append('Reclassified as an activity per user instruction rather than the original source.')
    provider.register('process_revision', draft)
    edited = chat(editing, 'Change BPMN: Send denial email to employee should be an action')
    assert not edited.needs_input, edited.reply
    assert '<bpmn:task id="E_DENY_EMAIL"' in coord.handoff.load(pid, H.BPMN)
    assert original.read_bytes() == before
    assert edited.agent_result.output['uncertainties'] == draft['uncertainties']
    saved = json.loads((tmp_path / 'bpmn' / edited.agent_result.artifacts_ref / 'ir.json').read_text())['data']
    assert saved['elements'][1]['evidence_refs'][-1].startswith('edit_')


def test_bpmn_unrenderable_revision_preserves_active(editing):
    chat(editing, PROCESS_TEXT)
    coord, pid, provider, _ = editing
    before = coord.handoff.snapshot(pid)
    draft = process_draft(provider)
    draft['relations'][0]['target'] = 'unknown'
    provider.register('process_revision', draft)
    rejected = chat(editing, 'Change BPMN: connect the new step')
    assert rejected.needs_input and not rejected.agent_result.ok
    assert coord.handoff.snapshot(pid) == before


@pytest.mark.parametrize('diagnostic', ['warning', 'error'])
def test_eflint_generation_and_edit_use_same_check_policy(editing, diagnostic):
    generate_eflint(editing)
    coord, pid, _, provider = editing
    candidate = spec(title='Revised consent')
    if diagnostic == 'warning':
        candidate['acts'][0].pop('source')
    else:
        candidate['acts'][0]['actor'] = 'unknown'
    for task in (TASK_DRAFT, TASK_REVISE, TASK_REPAIR):
        provider.register(task, candidate)
    generated = chat(editing, 'Generate eFLINT:\n' + REGULATION)
    before = coord.handoff.snapshot(pid)
    edited = chat(editing, 'Change eFLINT: Use Revised consent as the title')
    assert edited.needs_input == generated.needs_input == (diagnostic == 'error')
    assert edited.agent_result.output['status'] == generated.agent_result.output['status']
    assert edited.agent_result.output['rounds'] == generated.agent_result.output['rounds']
    if diagnostic == 'warning':
        assert edited.agent_result.output['summary']['warnings'] > 0
    else:
        assert coord.handoff.snapshot(pid) == before
