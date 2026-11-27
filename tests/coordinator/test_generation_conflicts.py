import pytest
from pydantic import TypeAdapter

from agents.contract import AgentHandler, AgentManifest, AgentResult, InProcessAgent
from agents.coordinator import handoff as H
from agents.coordinator.workbench import WorkbenchAction, WorkbenchPatch
from tests.eflint_property_author.test_properties import coordinator as build_coordinator


class Generator(AgentHandler):
    """Deterministic generator; `during` stands for a second client acting mid-generation."""
    during = staticmethod(lambda: None)

    def manifest(self):
        return AgentManifest(name="gen", version="1", capabilities=[])

    def handle(self, request):
        self.during()
        output = {"generate_eflint": {"status": "succeeded", "files": {"spec.eflint": "Fact generated."}},
                  "engineer_process": {"status": "succeeded", "bpmn_xml": "<generated/>"}}[request.intent]
        return AgentResult(agent="gen", intent=request.intent, output=output, artifacts_ref="run1")


@pytest.fixture
def setup(tmp_path):
    c, *_ = build_coordinator(tmp_path)
    gen = Generator()
    c.registry._agents["gen"] = InProcessAgent(gen)
    c.registry._intent_map.update(generate_eflint="gen", engineer_process="gen")
    c.patch_workbench("u", "p", WorkbenchPatch(legal_text="v1", description="desc"))
    return c, gen


def act(c, name):
    return c.typed_action("u", "p", TypeAdapter(WorkbenchAction).validate_python({"action": name}))


@pytest.mark.parametrize("name", ["generate_eflint", "generate_bpmn"])
def test_legal_text_saved_during_generation_survives(setup, name):
    c, gen = setup
    gen.during = lambda: c.patch_workbench("u", "p", WorkbenchPatch(legal_text="v2"))
    act(c, name)
    assert c.store.get("u", "p").legal_text == "v2"


def test_spec_saved_during_generation_is_not_overwritten(setup):
    c, gen = setup
    gen.during = lambda: c.import_artifact("u", "p", "eflint", "Fact user-saved.")
    act(c, "generate_eflint")
    assert "user-saved" in c.handoff.load("p", H.EFLINT)


@pytest.mark.parametrize("state", ["VERIFIED", "DEPLOYED"])
def test_regenerated_spec_invalidates_verification(setup, state):
    c, _ = setup
    project = c.store.get("u", "p")
    project.state = state
    c.store.save(project)
    response = act(c, "generate_eflint")
    assert c.store.get("u", "p").state == "MODEL_IN_PROGRESS"
    assert "Earlier verification no longer applies" in response.reply


def test_first_generated_spec_claims_no_invalidated_verification(setup):
    # Second review: a new project moves forward to MODEL_IN_PROGRESS, as an import does, but
    # there was no verification to invalidate.
    c, _ = setup
    project = c.store.get("u", "p")
    project.state = "INTENT_CAPTURED"
    c.store.save(project)
    response = act(c, "generate_eflint")
    assert c.store.get("u", "p").state == "MODEL_IN_PROGRESS"
    assert "no longer applies" not in response.reply


# --- Extensions: every slow agent call keeps newer work and never activates stale results ---------

import threading

from agents.coordinator.projects.store import ProjectNotFoundError
from tests.petri_net_generator._samples import MINIMAL as BPMN
from tests.test_project_artifacts import PN

DRAFT_REPLY = "Saved as draft; project changed"


def respond(gen, monkeypatch, outputs, during=lambda: None):
    """Let the generator answer ``outputs[intent]``, running ``during`` first (a second client)."""
    def handle(request):
        during()
        output = outputs[request.intent]
        status = "failed" if output.get("error") else "succeeded"
        return AgentResult(agent="gen", intent=request.intent, output=output, artifacts_ref="run2",
                           status=status, error=output.get("error"))
    monkeypatch.setattr(gen, "handle", handle)


def set_state(c, state):
    project = c.store.get("u", "p")
    project.state = state
    c.store.save(project)


@pytest.mark.parametrize("name", ["generate_eflint", "generate_bpmn"])
def test_description_saved_during_generation_survives_and_result_is_a_draft(setup, name):
    c, gen = setup
    before = c.handoff.snapshot("p")
    gen.during = lambda: c.patch_workbench("u", "p", WorkbenchPatch(description="desc v2"))
    response = act(c, name)
    project = c.store.get("u", "p")
    assert project.description == "desc v2"
    assert response.needs_input and DRAFT_REPLY in response.reply and "run1" in response.reply
    assert "run1" in project.runs and "not applied" in project.history[-1].summary
    assert c.handoff.snapshot("p") == before
    generated = c.workbench("u", "p")["generated"]["eflint" if name == "generate_eflint" else "bpmn"]
    assert generated["activated"] is False and generated["run_id"] == "run1"


def test_concurrent_history_survives_an_applied_generation(setup):
    c, gen = setup
    note = AgentResult(agent="regulatory_docs", intent="upload_document", output={})
    gen.during = lambda: c._record(c.store.get("u", "p"), "upload_document", note, "Concurrent upload", runs=False)
    act(c, "generate_eflint")
    summaries = [entry.summary for entry in c.store.get("u", "p").history]
    assert "Concurrent upload" in summaries and any("Generated eFLINT" in s for s in summaries)
    assert c.handoff.load("p", H.EFLINT) == "Fact generated."


@pytest.mark.parametrize("output", [
    {"error": "provider down"},
    {"status": "needs_review", "files": {"spec.eflint": "Fact bad."}, "summary": {"errors": 1}},
    {"status": "succeeded", "files": {"spec.eflint": "Fact same."}},
], ids=["failed", "needs-review", "unchanged"])
def test_generation_that_does_not_change_the_spec_keeps_verification(setup, monkeypatch, output):
    c, gen = setup
    c.handoff.save("p", H.EFLINT, "Fact same.")
    set_state(c, "VERIFIED")
    respond(gen, monkeypatch, {"generate_eflint": output})
    act(c, "generate_eflint")
    assert c.store.get("u", "p").state == "VERIFIED"
    assert c.handoff.load("p", H.EFLINT) == "Fact same."


@pytest.mark.parametrize("name", ["generate_eflint", "generate_bpmn"])
def test_deleted_project_is_not_recreated_by_a_late_result(setup, name):
    c, gen = setup
    gen.during = lambda: c.delete_project(c.store.get("u", "p"))
    act(c, name)
    with pytest.raises(ProjectNotFoundError):
        c.store.get("u", "p")
    assert not (c.handoff.root / "p").exists()


def test_retired_during_generation_is_not_activated(setup):
    c, gen = setup
    gen.during = lambda: set_state(c, "RETIRED")
    act(c, "generate_eflint")
    assert c.store.get("u", "p").state == "RETIRED"
    assert c.handoff.load("p", H.EFLINT) != "Fact generated."


def test_retired_project_refuses_chat_generation(setup):
    c, _ = setup
    set_state(c, "RETIRED")
    response = c.handle_message("u", "Generate eFLINT: Employees must register.", project_id="p")
    assert response.needs_input and "retired" in response.reply
    assert c.store.get("u", "p").state == "RETIRED" and c.handoff.load("p", H.EFLINT) != "Fact generated."


def test_chat_generation_keeps_concurrent_legal_text(setup):
    c, gen = setup
    spec = c.handoff.load("p", H.EFLINT)
    gen.during = lambda: c.patch_workbench("u", "p", WorkbenchPatch(legal_text="v2"))
    response = c.handle_message("u", "Generate eFLINT: Employees must register.", project_id="p")
    assert DRAFT_REPLY in response.reply
    assert c.store.get("u", "p").legal_text == "v2" and c.handoff.load("p", H.EFLINT) == spec


def test_edit_does_not_apply_when_legal_text_changed(setup):
    c, gen = setup
    spec = c.handoff.load("p", H.EFLINT)
    gen.during = lambda: c.patch_workbench("u", "p", WorkbenchPatch(legal_text="v2"))
    response = c.handle_message("u", "Change eFLINT: rename the fact", project_id="p")
    assert response.needs_input and "project changed" in response.reply
    assert c.store.get("u", "p").legal_text == "v2" and c.handoff.load("p", H.EFLINT) == spec


def test_net_import_during_translation_is_kept(setup, monkeypatch):
    c, gen = setup
    c.registry._intent_map["generate_petri_net"] = "gen"
    c.handoff.save_bpmn("p", BPMN)
    respond(gen, monkeypatch, {"generate_petri_net": {"pnml": "<pnml>generated</pnml>"}},
            during=lambda: c.import_artifact("u", "p", "petri_net", PN))
    response = act(c, "translate_bpmn")
    assert DRAFT_REPLY in response.reply
    assert c.handoff.load("p", H.PETRI_NET_TEXT) == PN and c.handoff.load("p", H.PNML) is None


def test_first_petri_net_does_not_change_the_lifecycle(setup, monkeypatch):
    c, gen = setup
    c.registry._intent_map["generate_petri_net"] = "gen"
    c.handoff.save_bpmn("p", BPMN)
    set_state(c, "MODEL_READY_FOR_VERIFICATION")
    respond(gen, monkeypatch, {"generate_petri_net": {"pnml": "<pnml>generated</pnml>"}})
    act(c, "translate_bpmn")
    assert c.handoff.load("p", H.PNML) == "<pnml>generated</pnml>"
    assert c.store.get("u", "p").state == "MODEL_READY_FOR_VERIFICATION"


@pytest.mark.parametrize("change", ["net import", "bpmn edit", "deletion"])
def test_automatic_translation_during_verification_never_overwrites(setup, monkeypatch, change):
    c, gen = setup
    c.registry._intent_map["generate_petri_net"] = "gen"
    c.handoff.save_bpmn("p", BPMN)
    c.handoff.save("p", H.QUALIFICATION, "Sequence finish Qualify as register.")
    during = {"net import": lambda: c.import_artifact("u", "p", "petri_net", PN),
              "bpmn edit": lambda: c.handoff.save_bpmn("p", BPMN + "<!-- edited concurrently -->"),
              "deletion": lambda: c.delete_project(c.store.get("u", "p"))}[change]
    respond(gen, monkeypatch, {"generate_petri_net": {"pnml": "<pnml>generated</pnml>"}}, during=during)
    response = c.handle_message("u", "Verify the process against eFLINT", project_id="p")
    assert response.needs_input and "couldn't derive a Petri net" in response.reply
    if change == "deletion":
        with pytest.raises(ProjectNotFoundError):
            c.store.get("u", "p")
        assert not (c.handoff.root / "p").exists()
    else:
        assert c.handoff.load("p", H.PNML) is None
        assert c.handoff.load("p", H.PETRI_NET_TEXT) == (PN if change == "net import" else None)


def test_spec_edit_during_property_check_is_not_overwritten(tmp_path):
    c, *_ = build_coordinator(tmp_path)
    pid = c.handle_message("u", "Propose eFLINT properties: Flag stays set", project_id="p").agent_result.artifacts_ref
    assert not c.handle_message("u", "Accept eFLINT properties " + pid, project_id="p").needs_input
    original = c.properties._remember_counterexample
    edit = threading.Thread(target=lambda: c.import_artifact("u", "p", "eflint", "Fact changed Identified by String."))

    def remember(*args, **kwargs):  # a second client saves a new spec while the result is committed
        edit.start()
        edit.join(0.2)  # blocked by the critical section
        return original(*args, **kwargs)

    c.properties._remember_counterexample = remember
    c.handle_message("u", "Check eFLINT properties", project_id="p")
    edit.join(5)
    assert not edit.is_alive()
    assert c.handoff.load("p", H.EFLINT).strip() == "Fact changed Identified by String."
    assert c.handoff.load("p", H.PROPERTIES_RESULT) is None  # the later edit discarded the older result


def test_registered_model_verifier_keeps_concurrent_legal_text(setup, monkeypatch):
    c, gen = setup
    c.handoff.discard("p", H.EFLINT)  # no eFLINT spec: chat verification uses the verify_model agent
    c.registry._intent_map["verify_model"] = "gen"
    set_state(c, "MODEL_READY_FOR_VERIFICATION")
    respond(gen, monkeypatch, {"verify_model": {"verdict": "passed"}},
            during=lambda: c.patch_workbench("u", "p", WorkbenchPatch(legal_text="v2")))
    response = c.handle_message("u", "please verify the model", project_id="p")
    project = c.store.get("u", "p")
    assert response.needs_input and "earlier inputs" in response.reply
    assert project.legal_text == "v2" and project.state == "MODEL_READY_FOR_VERIFICATION"


# --- Second review: the editor's revisions are checked where the generator reads its inputs -----


@pytest.mark.parametrize("name, method, field", [("generate_eflint", "_generate_eflint", "legal_text"),
                                                 ("generate_bpmn", "_engineer", "description")])
def test_save_between_the_workbench_check_and_the_generators_read_conflicts(setup, name, method, field):
    from agents.coordinator.artifacts import RevisionConflict
    c, gen = setup
    calls = []
    gen.during = lambda: calls.append(name)
    expected = {field: c.revisions(c.store.get("u", "p"))[field]}
    original = getattr(c, method)

    def after_another_tab_saved(*args, **kwargs):
        c.patch_workbench("u", "p", WorkbenchPatch(**{field: "v2"}))
        return original(*args, **kwargs)

    setattr(c, method, after_another_tab_saved)
    with pytest.raises(RevisionConflict):
        c.typed_action("u", "p", TypeAdapter(WorkbenchAction).validate_python(
            {"action": name, "expected_revisions": expected}))
    assert not calls  # the generator never saw text the editor had not reviewed


# --- Second review: a spec attached to a property request is replaced like an import ------------


def test_spec_attached_to_a_property_request_is_saved_onto_the_stored_project(tmp_path):
    from agents.coordinator.commands.qualification import (QualificationConversationRef, conversation_ref,
                                                           set_conversation_ref)
    c, *_ = build_coordinator(tmp_path)
    project = c.store.get("u", "p")
    set_conversation_ref(project, QualificationConversationRef(revision_id="q1", artifacts_fingerprint="f"))
    c.store.save(project)
    original, reads = c.properties._load, []

    def load(user_id, pid):  # another client saves right after the handler's first read
        loaded = original(user_id, pid)
        if not reads:
            reads.append(pid)
            other = original(user_id, pid)
            other.legal_text = "saved meanwhile"
            c.store.save(other)
        return loaded

    c.properties._load = load
    c.handle_message("u", "Propose eFLINT properties: Flag stays set\n```eflint\nFact other.\n```", project_id="p")
    stored = c.store.get("u", "p")
    assert stored.legal_text == "saved meanwhile"  # the attachment did not save a stale copy
    assert "Fact other." in c.handoff.load("p", H.EFLINT)
    assert stored.state == "MODEL_IN_PROGRESS" and conversation_ref(stored).status == "paused"
