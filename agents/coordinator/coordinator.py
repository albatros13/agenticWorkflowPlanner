"""The coordinator: intent -> project resolution -> state-gated action -> route -> persist.

Flow per message:

1. classify intent + slots;
2. resolve the project (create new / open existing / find similar via the semantic cache);
3. map the intent to a lifecycle *action* and check the state machine allows it — this is what
   *constrains the response* (a request that the current state forbids is refused, not run);
4. route to the sub-agent through the registry;
5. apply the state transition, record history, and persist.

A BPMN 2.0 document pasted into the message is split off *before* classification (in code) and
forwarded verbatim to the agent that needs it; the classifier only sees the prose. The same holds
for eFLINT-verification artifacts pasted as fenced code blocks (eFLINT spec, qualification rules,
analysis, PNML/.pn Petri net).
"""
from __future__ import annotations

import re
import json
import uuid
from contextlib import contextmanager, nullcontext

from pydantic import BaseModel, Field

from agents.contract import AgentRequest, AgentResult, AgentRegistry
from agents.contract.models import JobStatus
from agents.eflint_verifier.pnml import normalize_pnml, pn_transitions

from .cache.base import SemanticProjectCache, SimilarProject
from .commands.properties import PropertyCommands
from .commands.qualification import QualificationCommands, conversation_ref, latest_proposal
from .commands.qualification_chat import QualificationConversationCommands
from .cache.noop import NoOpSemanticCache
from . import handoff as H
from .handoff import ModelHandoff
from . import intent as I
from .counterexamples import CounterexampleCommands
from .artifacts import ProjectArtifacts
from .workbench import WorkbenchCommands
from .intent import HeuristicIntentClassifier, IntentClassifier
from .projects.models import HistoryEntry, Project, ProjectRef
from .projects.store import ProjectNotFoundError, ProjectStore
from .state.machine import StateMachine, StateMachineError


# Comparisons: the intent that lists the models of that kind, and what to call them.
COMPARABLE = {"compare_bpmn": ("list_bpmn", "BPMN models"),
              "compare_petri_nets": ("list_petri_nets", "Petri nets"),
              "compare_petriflow": ("list_petriflow", "Petriflow models")}


class CoordinatorResponse(BaseModel):
    reply: str
    intent: str
    project: ProjectRef | None = None
    state: str | None = None
    allowed_actions: list[str] = Field(default_factory=list)
    agent_result: AgentResult | None = None
    similar: list[SimilarProject] = Field(default_factory=list)
    needs_input: bool = False


# How a recognized intent maps onto a lifecycle action, given the current state.
def _model_warnings(result: AgentResult) -> str:
    """What the BPMN agent says is wrong with a model that it made."""
    found = result.output.get("model_warnings") or []
    return " Check the diagram, because the LLM's answer had mistakes:" + "".join(f"\n- {w}" for w in found) if found else ""


def _engineer_action(state: str) -> str | None:
    if state in ("INTENT_CAPTURED", "DESCRIPTION_DRAFTED"):
        return "createModel"
    if state in ("MODEL_IN_PROGRESS", "MODEL_READY_FOR_VERIFICATION", "VERIFICATION_FAILED"):
        return "refineModel"
    return None  # VERIFIED / IMPLEMENTATION_GENERATED / ... : engineering is gated off



class Coordinator(WorkbenchCommands, ProjectArtifacts, CounterexampleCommands):
    def __init__(
        self,
        *,
        registry: AgentRegistry,
        store: ProjectStore,
        machine: StateMachine,
        cache: SemanticProjectCache | None = None,
        classifier: IntentClassifier | None = None,
        handoff: ModelHandoff | None = None,
    ):
        self.registry = registry
        # Where generated models are shared with downstream agents; None disables the hand-off.
        self.handoff = handoff
        self.store = store
        self.machine = machine
        self.cache = cache or NoOpSemanticCache()
        self.classifier = classifier or HeuristicIntentClassifier()
        self._registered = frozenset(registry.intents())
        # Dedicated review/chat flows are composed handlers with explicit dependencies.
        dependencies = dict(store=store, handoff=handoff, registry=registry, machine=self.machine,
                            load=self._load, reply=self._reply, no_project=self._no_project,
                            record=self._record, apply=self._apply, note=self._note,
                            locked=self._locked, inputs_snapshot=self._inputs_snapshot)
        self.qualification = QualificationCommands(**dependencies)
        self.qualification_chat = QualificationConversationCommands(
            qualification=self.qualification, registered=self._registered, **dependencies)
        self.qualification.chat = self.qualification_chat
        self.properties = PropertyCommands(counterexample_snapshot=self._counterexample_snapshot,
                                           remember_counterexample=self._remember_counterexample,
                                           replace_model=self._replace_model, **dependencies)

    # --- public entry point ----------------------------------------------------
    def handle_message(
        self, user_id: str, text: str, *, project_id: str | None = None
    ) -> CoordinatorResponse:
        conversation = self.qualification_chat._qualification_conversation_route(user_id, text, project_id)
        if conversation is not None:
            return conversation
        properties = self.properties._property_command(user_id, text, project_id)
        if properties is not None:
            return properties
        qualification = self.qualification._qualification_command(user_id, text, project_id)
        if qualification is not None:
            return qualification
        prose, bpmn_xml = I.extract_bpmn_xml(text)
        prose, attachments = I.extract_attachments(prose)
        context = {"project_id": project_id}
        if bpmn_xml:
            context["attachment"] = "a BPMN 2.0 XML model (removed from the message text)"
        if attachments:
            context["attachments"] = sorted(attachments)
        edit = I.classify_edit(text)
        result = edit or self.classifier.classify(prose, context=context)
        intent, slots = result.intent, result.slots
        pid = project_id or slots.get("project_id")
        if intent == 'show_qualification_conversation':
            return self.qualification_chat.resume(user_id, pid)
        if intent == "propose_eflint_properties":
            return self.properties.propose(user_id, pid, prose, attachments)
        if intent.endswith("_eflint_properties"):
            return self._reply(self._load(user_id, pid), intent, needs_input=True,
                reply="Use: Propose eFLINT properties: <requirements>, or Show / Revise / Validate / Accept eFLINT properties <id>, or Check eFLINT properties to rerun an accepted set.")
        if slots.get("revision") and intent in (I.GENERATE_EFLINT, I.ENGINEER_PROCESS, "repair_qualification"):
            return self._edit_artifact(user_id, pid, intent, slots["change_instructions"] if edit else text)
        if intent in ("propose_qualification", "converse_qualification"):
            project = self._load(user_id, pid)
            if project is None:
                return self._no_project(intent)
            if project.state == 'RETIRED':
                return self._refused(project, intent, 'Cannot discuss qualification rules in a retired project')
            ref = conversation_ref(project)
            return self.qualification_chat._advance_qualification_conversation(
                project, text, fresh=not ref or ref.status in ('completed', 'cancelled'))
        if intent in ("repair_qualification", "validate_qualification", "show_qualification"):
            return CoordinatorResponse(intent=intent, needs_input=True,
                reply="Use: Show / Repair / Validate qualification proposal <id>; add : clarification for repair.")

        if intent == I.LIST_PROJECTS:
            return self._list(user_id)
        if intent == I.FIND_PROJECT:
            return self._find(user_id, slots.get("query", text))
        if intent == I.NEW_PROJECT:
            return self._new_project(user_id, slots, text)
        if intent in (I.OPEN_PROJECT, I.PROJECT_STATUS):
            return self._status(user_id, pid, intent)
        if intent == I.DELETE_PROJECT:
            return self._delete(user_id, pid)
        if intent == I.REVISE_DESCRIPTION:
            return self._revise(user_id, pid, slots)
        if intent == I.ENGINEER_PROCESS:
            return self._engineer(user_id, pid, slots, text)
        if intent == I.VERIFY_EFLINT:
            return self._verify_eflint(user_id, pid, slots, attachments, bpmn_xml)
        if intent == I.VERIFY_MODEL:
            return self._verify(user_id, pid, slots, attachments, bpmn_xml)
        if intent == I.GENERATE_PETRI_NET:
            return self._petri_net(user_id, pid, slots, bpmn_xml)
        if intent == I.GENERATE_PETRIFLOW:
            return self._petriflow(user_id, pid, bpmn_xml)
        if intent == I.LIST_CAPABILITIES:
            return CoordinatorResponse(reply=self._capabilities_text(), intent=intent)

        project = self._load(user_id, pid)
        if intent == I.GENERATE_EFLINT:
            return self._generate_eflint(project, slots, prose, attachments)
        if intent == I.VALIDATE_EFLINT:
            return self._validate_eflint(project, attachments)
        if intent == I.UPLOAD_DOCUMENT:
            return self._upload_document(project, slots, prose, attachments)
        if intent == I.FIND_DOCUMENTS:
            return self._find_documents(project, slots)
        if intent == I.VECTORIZE_DOCUMENT:
            return self._vectorize_document(project, slots)
        if intent == I.LIST_VECTORIZED:
            return self._list_vectorized(project, slots)
        if intent == I.SEARCH_VECTORS:
            return self._search_vectors(project, slots)
        if intent in COMPARABLE:
            return self.compare(project, intent, explain=bool(re.search(r"\bexplain\b", prose, re.IGNORECASE)))
        if intent in self._registered:  # an agent registered without a dedicated route
            return self._route_registered(project, intent, slots, prose, attachments, bpmn_xml)
        return CoordinatorResponse(
            reply="I couldn't tell what you'd like to do. " + self._capabilities_text(),
            intent=I.UNKNOWN,
            needs_input=True,
        )

    def delete_project(self, project: Project) -> None:
        """Remove a project with everything kept for it (store, semantic cache, hand-off area).
        The single implementation, used by the chat flow and the REST endpoint."""
        self.machine.apply(project.state, "deleteProject")  # validates it's allowed
        self.store.delete(project.user_id, project.id)
        self.cache.remove(project.id)
        if self.handoff:
            self.handoff.remove(project.id)

    # --- intent handlers -------------------------------------------------------
    def _edit_artifact(self, user_id: str, pid: str | None, intent: str, instructions: str) -> CoordinatorResponse:
        project = self._load(user_id, pid)
        if project is None:
            return self._no_project(intent)
        if project.state == "RETIRED":
            return self._refused(project, intent, "Cannot edit artifacts in a retired project.")
        if not self.machine.can(project.state, "reviseDescription"):
            return self._refused(project, intent, "Artifact edits are not allowed in this project state.")
        if not instructions.strip():
            return self._refused(project, intent, "Describe the change you want to make.")
        if not self.handoff:
            return self._refused(project, intent, "Shared artifact storage is unavailable.")
        if intent == "repair_qualification":
            return self._edit_qualification(project, instructions)
        filename = H.EFLINT if intent == I.GENERATE_EFLINT else H.BPMN
        with self._locked(project):  # read the agent's input together with the snapshot
            project = self._load(user_id, pid)
            if project is None:
                return self._no_project(intent)
            if project.state == "RETIRED":
                return self._refused(project, intent, "Cannot edit artifacts in a retired project.")
            current = self.handoff.load(project.id, filename)
            before = self._inputs_snapshot(project)
        if not current:
            return self._refused(project, intent, f"This project has no {filename} to edit. Generate it first.")
        result = self._invoke(intent, {"current_artifact": current, "run_ids": project.runs,
                                       "change_instructions": instructions}, project)
        if result is None:
            return self._refused(project, intent, "The artifact's agent is unavailable.")
        # A slow agent must not overwrite edits, history or lifecycle changes made while it ran.
        with self._locked(project):
            latest = self._load(user_id, pid)
            if latest is None:
                return self._no_project(intent)
            if self._inputs_snapshot(latest) != before:
                self._note(latest, intent, result, "Edit not applied: project changed during generation")
                self.store.save(latest)
                return self._reply(latest, intent, agent_result=result, needs_input=True,
                                   reply="The project changed while this edit was running. Retry against the current artifact.")
            project = latest
            out = result.output
            content = (out.get("files") or {}).get("spec.eflint") if filename == H.EFLINT else out.get("bpmn_xml")
            # Match each agent's initial generation policy: BPMN diagnostics are
            # informational; eFLINT must finish its existing check/repair pipeline.
            valid = result.ok and bool(content) and (filename == H.BPMN or out.get("status") == "succeeded")
            if not valid:
                self._note(project, intent, result, "Artifact edit needs review", record_failed_run=True)
                self.store.save(project)
                checks = out.get("validation") or {}
                details = (result.error or _top_errors(out)
                           or "; ".join(checks.get("bpmn_errors", []) + checks.get("connectivity_errors", []))
                           or "Review the returned validation findings.")
                return self._reply(project, intent, agent_result=result, needs_input=True,
                                   reply=f"The edit could not be applied. The current artifact is unchanged. {details}")
            self.handoff.save(project.id, filename, content)
            self.handoff.invalidate_after_edit(project.id, filename)
            self._apply(project, intent, "reviseDescription", semantics_changed=True,
                        agent=result.agent, summary=f"Edited {filename}: {instructions}")
            self._note(project, intent, result, f"Saved edited {filename}")
            self.store.save(project)
        return self._reply(project, intent, agent_result=result,
                           reply=f"Updated {filename}. Previous verification is outdated." + _model_warnings(result))

    def _edit_qualification(self, project: Project, instructions: str) -> CoordinatorResponse:
        """Use the accepted proposal, or the most recent draft when no rules are active."""
        intent = "repair_qualification"
        rules = self.handoff.load(project.id, H.QUALIFICATION)
        accepted = json.loads(self.handoff.load(project.id, "qualification-accepted.json") or "null")
        proposal_id = None
        if rules and accepted:
            proposal_id = accepted.get("proposal_id")
            if H.record_hash(rules) != accepted.get("rules_fingerprint"):
                proposal_id = None
        elif not rules:
            candidate = latest_proposal(project)
            proposal_id = candidate if candidate in project.runs else None
        if not proposal_id:
            return self._refused(project, intent, "No saved proposal matches the current qualification rules. "
                                 "Propose qualification rules first, or use Repair qualification proposal <id>: <instructions>.")
        return self.qualification.qualification_operation(project.user_id, project.id, "repair", proposal_id,
                                                          feedback=instructions)

    def _list(self, user_id: str) -> CoordinatorResponse:
        refs = self.store.list(user_id)
        names = ", ".join(f"{r.name} [{r.state}]" for r in refs) or "none yet"
        return CoordinatorResponse(reply=f"You have {len(refs)} project(s): {names}.", intent=I.LIST_PROJECTS)

    def _find(self, user_id: str, query: str) -> CoordinatorResponse:
        similar = self.cache.find_similar(query, user_id=user_id)
        if not similar:  # fall back to naive substring search until the cache is implemented
            refs = self.store.search(user_id, query)
            similar = [SimilarProject(ref=r, score=0.0) for r in refs]
        if similar:
            listed = ", ".join(s.ref.name for s in similar)
            return CoordinatorResponse(reply=f"Found similar project(s): {listed}.", intent=I.FIND_PROJECT, similar=similar)
        return CoordinatorResponse(reply="No similar projects found.", intent=I.FIND_PROJECT)

    def _new_project(self, user_id: str, slots: dict, text: str) -> CoordinatorResponse:
        description = slots.get("process_description", text)
        # Offer existing/similar projects before creating a duplicate (no-op today -> []).
        similar = self.cache.find_similar(description, user_id=user_id)
        if similar and not slots.get("force"):
            listed = ", ".join(s.ref.name for s in similar)
            return CoordinatorResponse(
                reply=f"Similar project(s) already exist: {listed}. Open one, or say 'new project' "
                "again to create a fresh one.",
                intent=I.NEW_PROJECT, similar=similar, needs_input=True,
            )
        project = self._create_project(user_id, slots.get("project_name"), description)
        # If a description was supplied, advance INTENT_CAPTURED -> DESCRIPTION_DRAFTED.
        if description.strip():
            self._apply(project, I.NEW_PROJECT, "createDescription", summary="Captured description")
        self.store.save(project)
        self.cache.index_project(project)
        return self._ok(project, I.NEW_PROJECT, f"Created project '{project.name}'.")

    def _status(self, user_id: str, pid: str | None, intent: str) -> CoordinatorResponse:
        project = self._load(user_id, pid)
        if project is None:
            return self._no_project(intent)
        return self._ok(project, intent, f"Project '{project.name}' is in state {project.state}.")

    def _delete(self, user_id: str, pid: str | None) -> CoordinatorResponse:
        project = self._load(user_id, pid)
        if project is None:
            return self._no_project(I.DELETE_PROJECT)
        self.delete_project(project)
        return CoordinatorResponse(reply=f"Deleted project '{project.name}'.", intent=I.DELETE_PROJECT)

    def _revise(self, user_id: str, pid: str | None, slots: dict) -> CoordinatorResponse:
        project = self._load(user_id, pid)
        if project is None:
            return self._no_project(I.REVISE_DESCRIPTION)
        project.description = slots.get("process_description", project.description)
        changed = bool(slots.get("semantics_changed"))
        try:
            tr = self._apply(
                project, I.REVISE_DESCRIPTION, "reviseDescription",
                semantics_changed=changed, summary="Revised description",
            )
        except StateMachineError as exc:
            return self._refused(project, I.REVISE_DESCRIPTION, str(exc))
        self.store.save(project)
        self.cache.index_project(project)
        note = " Prior verification/approvals were invalidated; re-verification is required." if tr.invalidated else ""
        return self._ok(project, I.REVISE_DESCRIPTION, f"Updated description.{note}")

    def _engineer(self, user_id: str, pid: str | None, slots: dict, text: str, *,
                  use_saved_description: bool = False, expected_revisions: dict | None = None) -> CoordinatorResponse:
        description = slots.get("process_description", text)
        project = self._load(user_id, pid)
        if project is None and pid:
            return self._no_project(I.ENGINEER_PROCESS)  # never silently replace a named project
        if project is None:  # implicit new project from the description
            project = self._create_project(user_id, slots.get("project_name"), description)
            self._apply(project, I.ENGINEER_PROCESS, "createDescription", summary="Captured description")
            self.store.save(project)  # persisted before any early return below

        with self._locked(project):  # read the agent's inputs together with the snapshot
            project = self._load(user_id, project.id)
            if project is None:
                return self._no_project(I.ENGINEER_PROCESS)
            if expected_revisions is not None:  # the editor's view, checked where inputs are read
                self._expect_revisions(project, expected_revisions)
            if use_saved_description:
                description = project.description
                if not description.strip():
                    return self._reply(project, I.ENGINEER_PROCESS, needs_input=True,
                                       reply="Save a process description first.")
            payload = {"text": description, "process_name": project.name}
            before = self._inputs_snapshot(project)
        action = _engineer_action(project.state)
        if action is None or not self.machine.can(project.state, action):
            return self._refused(
                project, I.ENGINEER_PROCESS,
                f"Engineering a model isn't applicable in state {project.state}.",
            )

        result = self._invoke(I.ENGINEER_PROCESS, payload, project)
        if result is None:
            return self._refused(project, I.ENGINEER_PROCESS, "The text->BPMN agent is not available.")
        if not result.ok:
            self._record(project, I.ENGINEER_PROCESS, result, f"Agent failed: {result.error}")
            return self._reply(project, I.ENGINEER_PROCESS, agent_result=result,
                               reply=f"The model could not be generated: {result.error}")

        with self._locked(project):
            latest = self._load(user_id, project.id)
            if latest is None:
                return self._no_project(I.ENGINEER_PROCESS)
            if self._inputs_snapshot(latest) != before:
                self._note(latest, I.ENGINEER_PROCESS, result, "Generated BPMN not applied: project changed during generation")
                self.store.save(latest)
                return self._reply(latest, I.ENGINEER_PROCESS, agent_result=result, needs_input=True,
                                   reply=_not_applied("BPMN model", result))
            project = latest
            if self.handoff and result.output.get("bpmn_xml"):
                if H.normalized(self.handoff.load_bpmn(project.id)) != H.normalized(result.output["bpmn_xml"]):
                    self.handoff.save_bpmn(project.id, result.output["bpmn_xml"])
                    self.handoff.invalidate_after_edit(project.id, H.BPMN)
            if result.artifacts_ref:
                project.runs.append(result.artifacts_ref)
            self._apply(project, I.ENGINEER_PROCESS, action, agent=result.agent, summary="Generated/updated BPMN model")
            self.store.save(project)
        self.cache.index_project(project)
        return self._reply(project, I.ENGINEER_PROCESS, agent_result=result,
                           reply=f"Generated a BPMN model for '{project.name}' (now {project.state})."
                           + _model_warnings(result))

    def _verify(self, user_id: str, pid: str | None, slots: dict | None = None,
                attachments: dict | None = None, bpmn_xml: str | None = None) -> CoordinatorResponse:
        project = self._load(user_id, pid)
        if project is None:
            return self._no_project(I.VERIFY_MODEL)
        # The eFLINT verifier is the verification agent whenever the project has its inputs.
        if self.registry.get_for_intent(I.VERIFY_EFLINT) is not None and (
                (attachments or {}).get("eflint") or (self.handoff and self.handoff.load(project.id, H.EFLINT))):
            return self._verify_eflint(user_id, pid, slots or {}, attachments or {}, bpmn_xml)
        with self._locked(project):  # read the agent's inputs together with the snapshot
            project = self._load(user_id, project.id)
            if project is None:
                return self._no_project(I.VERIFY_MODEL)
            payload: dict = {"text": project.description}
            model = bpmn_xml or (self.handoff.load_bpmn(project.id) if self.handoff else None)
            if model:
                payload["bpmn_xml"] = model
            before = self._inputs_snapshot(project)
        if not self.machine.can(project.state, "startVerification"):
            return self._refused(
                project, I.VERIFY_MODEL,
                f"Verification isn't applicable in state {project.state}; mark the model ready first.",
            )
        result = self._invoke(I.VERIFY_MODEL, payload, project)
        if result is None:
            return self._refused(
                project, I.VERIFY_MODEL,
                "A verification agent isn't wired in yet (planned external agent).",
            )
        # A verification agent reports output.verdict = passed | failed; anything else is recorded
        # as an inconclusive run and leaves the lifecycle where it is.
        verdict = (result.output or {}).get("verdict") if result.ok else None
        with self._locked(project):
            latest = self._load(user_id, project.id)
            if latest is None:
                return self._no_project(I.VERIFY_MODEL)
            if self._inputs_snapshot(latest) != before:
                self._note(latest, I.VERIFY_MODEL, result, "Verification result is outdated: inputs changed")
                self.store.save(latest)
                return self._reply(latest, I.VERIFY_MODEL, agent_result=result, needs_input=True,
                                   reply="The project changed during verification. This result applies to earlier inputs; verify again.")
            project = latest
            if verdict in ("passed", "failed"):
                self._apply(project, I.VERIFY_MODEL, "startVerification", agent=result.agent,
                            summary="Started verification")
                done = "completeVerificationSuccess" if verdict == "passed" else "completeVerificationFailure"
                self._apply(project, I.VERIFY_MODEL, done, agent=result.agent, summary=f"Verification {verdict}")
                reply = f"Verification {verdict.upper()}; the project is now {project.state}."
            else:
                reply = (f"Verification could not be completed: {result.error}" if not result.ok
                         else "The verification was inconclusive; the project state is unchanged.")
                self._note(project, I.VERIFY_MODEL, result, reply)
            self.store.save(project)
        return self._reply(project, I.VERIFY_MODEL, reply=reply, agent_result=result,
                           needs_input=verdict != "passed")

    def _petri_net(self, user_id: str, pid: str | None, slots: dict, bpmn_xml: str | None, *,
                   expected_revisions: dict | None = None) -> CoordinatorResponse:
        """Forward a BPMN/text -> Petri net job. Source priority: BPMN attached to the message, a
        description in the message, the active project's BPMN model, the project's description.

        Producing a Petri net is a derived view of the model, so it records history but does not
        move the project through the lifecycle (and is not gated by it).
        """
        project = self._load(user_id, pid)
        description = (slots.get("process_description") or "").strip()
        before, foreign = None, False
        with self._locked(project) if project else nullcontext():  # inputs read with the snapshot
            if project:
                project = self._load(user_id, project.id)
            if project and expected_revisions is not None:  # the editor's view, checked where inputs are read
                self._expect_revisions(project, expected_revisions)
            model = self.handoff.load_bpmn(project.id) if (project and self.handoff) else None
            if bpmn_xml:
                payload, source = {"input_type": "bpmn_xml", "bpmn_xml": bpmn_xml}, "the attached BPMN model"
            elif description:
                payload, source = {"input_type": "text", "text": description}, "your description"
            elif model:
                payload, source = {"input_type": "bpmn_xml", "bpmn_xml": model}, f"the BPMN model of '{project.name}'"
            elif project and project.description.strip():
                payload, source = {"input_type": "text", "text": project.description}, \
                    f"the description of '{project.name}'"
            else:
                return self._reply(project, I.GENERATE_PETRI_NET, needs_input=True, reply=(
                    "To build a Petri net, paste a BPMN 2.0 model, describe the process "
                    "(e.g. 'Petri net for: ...'), or open a project that has a model."))
            if project:
                payload["model_name"] = project.name
                before = self._inputs_snapshot(project)
                # A net from the message's own BPMN or description replaces the project's model;
                # one derived from the project's BPMN or description is only a derived view.
                foreign = (H.normalized(bpmn_xml) != H.normalized(model) if bpmn_xml else
                           bool(description) and H.normalized(description) != H.normalized(project.description))
        # DOT lets the chat demo draw the net without a second round trip.
        result = self._invoke(I.GENERATE_PETRI_NET, {**payload, "output_formats": ["pnml", "dot"]}, project)
        if result is None:
            return self._reply(project, I.GENERATE_PETRI_NET, needs_input=True,
                               reply="The Petri net generator agent is not available.")
        out = result.output or {}

        if not result.ok:
            reply = f"The Petri net could not be generated from {source}: {result.error}"
            summary = f"Petri net generation failed: {result.error}"
        elif out.get("status") == "needs_clarification":
            questions = " ".join(f"({i}) {a['question']}" for i, a in enumerate(out.get("ambiguities", []), 1)
                                 if a.get("severity") == "blocking")
            reply = (f"Before I can build the Petri net, please clarify: {questions} "
                     "Then send the description again with the answers.")
            summary = "Petri net generation needs clarification"
        else:
            n, v = out.get("net_summary") or {}, out.get("validation") or {}
            soundness = {"passed": "the soundness check passed",
                         "failed": f"the soundness check FAILED ({v.get('soundness_detail', '')})",
                         }.get(v.get("soundness"), "soundness was not checked")
            reply = (f"Generated a workflow Petri net from {source}: {n.get('places')} places, "
                     f"{n.get('transitions')} transitions ({n.get('silent_transitions')} silent); {soundness}.")
            if out.get("assumptions"):
                reply += " Assumptions: " + "; ".join(out["assumptions"])
            warnings = [w["message"] for w in out.get("warnings", []) if w.get("severity") == "warning"]
            if warnings:
                reply += " Warning: " + " ".join(warnings)
            summary = f"Generated Petri net (PNML run {result.artifacts_ref})"

        if project:
            with self._locked(project):
                latest = self._load(user_id, project.id)
                if latest is None:
                    return self._no_project(I.GENERATE_PETRI_NET)
                project = latest
                applies = bool(result.ok and self.handoff and out.get("pnml"))
                if applies and self._inputs_snapshot(project) != before:
                    self._note(project, I.GENERATE_PETRI_NET, result,
                               "Generated Petri net not applied: project changed during generation")
                    self.store.save(project)
                    return self._reply(project, I.GENERATE_PETRI_NET, agent_result=result, needs_input=True,
                                       reply=_not_applied("Petri net", result))
                if applies and project.state == "RETIRED":
                    reply += " It was not saved: the project is retired."
                elif applies:
                    self._replace_model(project, I.GENERATE_PETRI_NET, H.PNML, out["pnml"], revise=foreign,
                                        summary=f"Replaced {H.PNML} with a net from {source}")
                self._note(project, I.GENERATE_PETRI_NET, result, summary)
                self.store.save(project)
        return self._reply(project, I.GENERATE_PETRI_NET, reply=reply, agent_result=result,
                           needs_input=not result.ok or out.get("status") == "needs_clarification")

    def _petriflow(self, user_id: str, pid: str | None, bpmn_xml: str | None) -> CoordinatorResponse:
        """Make a Petriflow model of the BPMN in the message, else of the project's BPMN model. It is
        an export: kept by its agent and noted in the project's history, not among the project's models."""
        project = self._load(user_id, pid)
        model = bpmn_xml or (self.handoff.load_bpmn(project.id) if project and self.handoff else None)
        if not model:
            return self._reply(project, I.GENERATE_PETRIFLOW, needs_input=True, reply=(
                "A Petriflow model is made from a BPMN model: paste one, or open a project that has one."))
        source = "the attached BPMN model" if bpmn_xml else f"the BPMN model of '{project.name}'"
        payload = {"input_type": "bpmn_xml", "bpmn_xml": model}
        if project:
            payload["model_name"] = project.name
        result = self._invoke(I.GENERATE_PETRIFLOW, payload, project)
        if result is None:
            return self._reply(project, I.GENERATE_PETRIFLOW, needs_input=True,
                               reply="The Petriflow generator agent is not available.")
        if result.ok:
            out = result.output or {}
            n, v = out.get("model_summary") or {}, out.get("validation") or {}
            reply = (f"Generated a Petriflow model from {source}: {n.get('transitions')} steps, {n.get('places')} places, "
                     f"roles: {', '.join(n.get('roles') or []) or 'none'}. {v.get('soundness_detail', '')}")
            notes = [f["message"] for f in (*v.get("findings", []), *out.get("warnings", [])) if f["severity"] != "info"]
            reply += "".join(f"\n- {note}" for note in notes)
            reply += f"\nIt is saved as {result.artifacts_ref}; open or download it in the Petriflow demo."
            summary = f"Generated Petriflow model (run {result.artifacts_ref})"
        else:
            reply = f"The Petriflow model could not be generated from {source}: {result.error}"
            summary = f"Petriflow generation failed: {result.error}"
        self._record(project, I.GENERATE_PETRIFLOW, result, summary)
        return self._reply(project, I.GENERATE_PETRIFLOW, reply=reply, agent_result=result, needs_input=not result.ok)

    # --- eFLINT verification ---------------------------------------------------------------
    def _verify_eflint(self, user_id: str, pid: str | None, slots: dict, attachments: dict,
                       bpmn_xml: str | None) -> CoordinatorResponse:
        """Verify the process (Petri net) against an eFLINT specification via the eflint_verifier.

        Inputs come from the message (fenced blocks / pasted PNML or BPMN) or, failing that, the
        active project's hand-off area; anything attached is stored there for the next run. With
        no Petri net but a BPMN model, the Petri net generator is called first. Without an analysis
        document the verifier checks compliance (no normative violation within the bound).

        A conclusive verdict on a project that is MODEL_READY_FOR_VERIFICATION drives the lifecycle
        (startVerification -> completeVerificationSuccess/Failure); otherwise the check is recorded
        in the history as an ad-hoc run without changing the state.
        """
        intent = I.VERIFY_EFLINT
        project = self._load(user_id, pid)
        agent = self.registry.get_for_intent(I.VERIFY_EFLINT)
        if agent is None:
            return self._reply(project, intent, needs_input=True,
                               reply="The eFLINT verifier agent is not available.")
        store = self.handoff if (project and self.handoff) else None

        def pick(kind: str) -> tuple[str | None, str]:
            if attachments.get(kind):
                return attachments[kind], "attached"
            if kind in ("pnml", "pn") and (attachments.get("pnml") or attachments.get("pn")):
                return None, ""  # an attached net replaces the stored one in either format
            if store:
                content = store.load(project.id, _ATTACHMENT_FILES[kind])
                if content:
                    return content, "the project's"
            return None, ""

        notes: list[str] = []
        # 1. The physical model: attached/stored Petri net, else derived from a BPMN model. The
        # generator call runs without locks and saves its net only if the project is unchanged.
        generated = generated_from = None
        if not (pick("pnml")[0] or pick("pn")[0]) and (bpmn_xml or (store and store.load_bpmn(project.id))):
            generated = self._generate_pnml(project, bpmn_xml)
            if not isinstance(generated, str):
                return self._reply(project, intent, needs_input=True, agent_result=generated, reply=(
                    f"I couldn't derive a Petri net from the BPMN model: {generated.error}"))
            generated_from = "attached" if bpmn_xml else "the project's"
            notes.append("I generated the Petri net from the BPMN model first.")

        before = advice_snapshot = None
        with self._locked(project) if project else nullcontext():  # inputs read with the snapshot
            if project:
                project = self._load(user_id, project.id)
                if project is None:
                    return self._no_project(intent)
                if store and any(attachments.get(kind) for kind in _ATTACHMENT_FILES):
                    if project.state == "RETIRED":
                        notes.append("The attached inputs were not saved: the project is retired.")
                    elif self._store_attachments(project, intent, attachments):
                        self.store.save(project)
            physical, physical_from = None, ""
            pnml, origin = pick("pnml")
            pn, pn_origin = pick("pn")
            if generated and not (pnml or pn):  # no project storage: the net exists only here
                pnml = generated
            if pnml:
                physical = {"language": "petri-net", "format": "pnml", "source": pnml}
                physical_from = (f"the Petri net generated from {generated_from} BPMN model" if pnml == generated
                                 else f"{origin} Petri net")
            elif pn:
                physical, physical_from = {"language": "petri-net", "format": "pn", "source": pn}, f"{pn_origin} Petri net"
            eflint, eflint_origin = pick("eflint")
            rules, _ = pick("qualification")
            analysis, analysis_origin = pick("analysis")
            if project:
                before = self._inputs_snapshot(project)
                advice_snapshot = self._counterexample_snapshot(project)

        missing = [label for label, value in (("a process model (PNML / .pn Petri net, or a BPMN model)", physical),
                                              ("an eFLINT specification", eflint),
                                              ("qualification rules", rules)) if not value]
        if missing:
            pending = self.qualification._pending_qualification_reply(project) if not rules and physical and eflint else None
            return self._reply(project, intent, needs_input=True,
                               reply=pending or self._missing_inputs_reply(missing, physical, eflint))

        if not attachments.get("qualification") and self.qualification._qualification_stale(project):
            return self._reply(project, intent, needs_input=True,
                               reply="Accepted qualification rules are stale; propose and accept new rules, or supply fresh manual rules.")
        payload = {"physical": physical, "normative": {"language": "eflint", "source": eflint},
                   "qualification": rules}
        if slots.get("operation") == "compliance-check":
            payload["operation"] = "compliance-check"
        elif analysis:
            payload["analysis"] = analysis
        payload["options"] = {"verbose": True}
        if isinstance(slots.get("max_states"), int) and slots["max_states"] >= 0:
            payload["options"]["max_states"] = slots["max_states"]
        result = self._invoke(intent, payload, project)
        out = result.output
        out.update(checked_inputs=payload, checked_options=payload["options"])

        if not result.ok:
            reply = f"The eFLINT verification could not be completed: {result.error}"
            summary = f"eFLINT verification error: {result.error}"
        else:
            verdict = out.get("verdict")
            headline = {"passed": "Verification PASSED", "failed": "Verification FAILED",
                        }.get(verdict, "Verification was INCONCLUSIVE")
            reply = (f"{headline} — {physical_from} checked against {eflint_origin} eFLINT specification "
                     f"({out.get('operation')}): {out.get('summary')}.")
            if out.get("analysis_generated"):
                notes.append("No analysis was supplied, so I checked that no normative violation occurs in any "
                             f"execution over all {len(out.get('physical_transitions', []))} process transitions.")
            elif analysis_origin == "the project's":
                notes.append("I used the project's stored analysis document.")
            if verdict == "passed" and out.get("operation") != "plan":
                notes.append("This is a bounded check: it holds up to the search bound, not for longer executions.")
            summary = f"eFLINT verification {verdict}: {out.get('summary')}"
        if out.get("renamed"):
            pairs = list(out["renamed"].items())
            shown = ", ".join(f"'{a}' → {b}" for a, b in pairs[:8]) + (" …" if len(pairs) > 8 else "")
            notes.append(f"Petri net names were normalised for the verifier ({shown}); rules and analyses use the new names.")

        if project:
            # Freshness, the counterexample association, lifecycle and history: one critical section.
            with self._locked(project):
                latest = self._load(user_id, project.id)
                if latest is None:
                    return self._no_project(intent)
                if self._inputs_snapshot(latest) != before:
                    out["outdated"] = True
                    self._remember_counterexample(latest, result, advice_snapshot)
                    self._note(latest, intent, result, "Verification result is outdated: inputs changed")
                    self.store.save(latest)
                    return self._reply(latest, intent, agent_result=result, needs_input=True,
                                       reply="The project changed during verification. This result applies to earlier inputs; verify again.")
                project = latest
                self._remember_counterexample(project, result, advice_snapshot)
                verdict = out.get("verdict") if result.ok else None
                if (verdict in ("passed", "failed") and out.get("operation") in ("model-check", "compliance-check")
                        and self.machine.can(project.state, "startVerification")):
                    if result.artifacts_ref:
                        project.runs.append(result.artifacts_ref)
                    self._apply(project, intent, "startVerification", agent=result.agent,
                                summary="Started eFLINT verification")
                    done = "completeVerificationSuccess" if verdict == "passed" else "completeVerificationFailure"
                    self._apply(project, intent, done, agent=result.agent, summary=summary)
                    notes.append(f"The project is now {project.state}.")
                else:
                    self._note(project, intent, result, summary, record_failed_run=True)
                self.store.save(project)
        if notes:
            reply += " " + " ".join(notes)
        return self._reply(project, intent, reply=reply, agent_result=result,
                           needs_input=not result.ok or out.get("verdict") != "passed")

    def _store_attachments(self, project: Project, intent: str, attachments: dict) -> bool:
        """Remember what a verify message attached, for "verify again"; whether anything changed.

        Call it inside ``_locked`` on a freshly loaded, non-retired project. Attached models
        replace the stored ones as an import does. Only in MODEL_READY_FOR_VERIFICATION is the
        lifecycle kept, because the verification that follows checks exactly these inputs; in
        later states earlier verification no longer applies. Attached rules are adopted as the
        accepted rules are."""
        changed = False
        revise = not self.machine.can(project.state, "startVerification")
        # Models first: a replaced model marks the stored rules stale, which rules attached with
        # it then supersede.
        for kind in ("eflint", "pnml", "pn", "analysis", "qualification"):
            filename, content = _ATTACHMENT_FILES[kind], attachments.get(kind)
            if not content:
                continue
            if kind in ("eflint", "pnml", "pn"):
                changed |= self._replace_model(project, intent, filename, content, revise=revise,
                                               summary=f"Replaced {filename} with an attached model")
                continue
            markers = ("qualification-accepted.json", H.QUALIFICATION_STALE) if kind == "qualification" else ()
            if H.normalized(self.handoff.load(project.id, filename)) == H.normalized(content) and not any(
                    self.handoff.load(project.id, name) is not None for name in markers):
                continue
            self.handoff.save(project.id, filename, content)
            for name in markers:  # attached rules replace any accepted proposal and its staleness
                self.handoff.discard(project.id, name)
            if kind == "qualification":
                self._apply(project, intent, "adoptQualificationRules", summary="Adopted attached qualification rules")
            changed = True
        return changed

    def _generate_pnml(self, project: Project | None, bpmn_xml: str | None) -> str | AgentResult:
        """BPMN -> PNML through the Petri net generator; the PNML, or the failed AgentResult.

        Without ``bpmn_xml`` the project's BPMN is used, read together with the snapshot. The
        generated net is saved only if the project did not change while it was generated."""
        before, foreign = None, False
        with self._locked(project) if project else nullcontext():  # inputs read with the snapshot
            if project:
                project = self._load(project.user_id, project.id)
                if project is None:
                    return AgentResult(agent="coordinator", intent=I.GENERATE_PETRI_NET, status=JobStatus.failed,
                                       error="the project no longer exists")
                stored_bpmn = self.handoff.load_bpmn(project.id) if self.handoff else None
                foreign = bpmn_xml is not None and H.normalized(bpmn_xml) != H.normalized(stored_bpmn)
                if bpmn_xml is None:
                    bpmn_xml = stored_bpmn
                before = self._inputs_snapshot(project)
        if not bpmn_xml:
            return AgentResult(agent="coordinator", intent=I.GENERATE_PETRI_NET, status=JobStatus.failed,
                               error="the project has no BPMN model")
        payload = {"input_type": "bpmn_xml", "bpmn_xml": bpmn_xml, "output_formats": ["pnml"]}
        if project:
            payload["model_name"] = project.name
        result = self._invoke(I.GENERATE_PETRI_NET, payload, project)
        if result is None:
            return AgentResult(agent="coordinator", intent=I.GENERATE_PETRI_NET, status=JobStatus.failed,
                               error="the Petri net generator agent is not available")
        pnml = (result.output or {}).get("pnml")
        if not result.ok or not pnml:
            if result.ok:
                result = result.model_copy(update={"status": JobStatus.failed, "error": result.error or (
                    "the generator returned no inline PNML" if (result.output or {}).get("status") != "needs_clarification"
                    else "the BPMN model is ambiguous; generate the Petri net first to answer its questions")})
            return result
        if project and self.handoff:
            with self._locked(project):
                latest = self._load(project.user_id, project.id)
                if latest is None:
                    return result.model_copy(update={"status": JobStatus.failed,
                                                     "error": "the project was deleted while its Petri net was generated"})
                if self._inputs_snapshot(latest) != before:
                    self._note(latest, I.GENERATE_PETRI_NET, result,
                               "Generated Petri net not applied: project changed during generation")
                    self.store.save(latest)
                    return result.model_copy(update={"status": JobStatus.failed, "error": (
                        "the project changed while its Petri net was being generated, so it was not saved; verify again")})
                if latest.state == "RETIRED":
                    return pnml  # used for this check only; a retired project is not changed
                if foreign:  # a net from a BPMN attached to the message replaces the project's model
                    self._replace_model(latest, I.GENERATE_PETRI_NET, H.PNML, pnml,
                                        revise=not self.machine.can(latest.state, "startVerification"),
                                        summary=f"Replaced {H.PNML} with a net from an attached BPMN model")
                else:
                    self.handoff.save(project.id, H.PNML, pnml)
                if result.artifacts_ref:
                    latest.runs.append(result.artifacts_ref)
                self.store.save(latest)
        return pnml

    def _missing_inputs_reply(self, missing: list[str], physical: dict | None, eflint: str | None) -> str:
        reply = ("To verify the process against an eFLINT specification I still need "
                 + ", ".join(missing) + ". Paste each as a fenced code block in your message — ```eflint, "
                 "```qualification (rules mapping process steps to eFLINT acts/events, ending in '.'), "
                 "optionally ```analysis (properties; otherwise I check that no violation occurs), and "
                 "```pnml or ```pn for the Petri net. They are kept with the project for later runs.")
        if not eflint and self.registry.get_for_intent(I.GENERATE_EFLINT) is not None:
            reply += " I can also generate the eFLINT specification from a regulation: ask me to 'generate eFLINT from <document>'."
        if physical is not None:  # tell the user the (normalised) transition names to use in rules
            names = _transition_names(physical)
            if names:
                reply += " Process transitions: " + ", ".join(names) + "."
        if eflint:
            acts = re.findall(r"^\s*(?:Act|Event)\s+([A-Za-z_][\w-]*)", eflint, flags=re.MULTILINE)
            if acts:
                reply += " eFLINT acts/events: " + ", ".join(dict.fromkeys(acts)) + "."
        return reply

    # --- eFLINT authoring ------------------------------------------------------------------
    def _generate_eflint(self, project: Project | None, slots: dict, prose: str, attachments: dict, *,
                         use_saved_legal_text: bool = False, expected_revisions: dict | None = None) -> CoordinatorResponse:
        """Formalise regulatory text as eFLINT. Source priority: the project's saved legal text when
        ``use_saved_legal_text``, a pasted document, text after a colon, a named library document,
        the message itself when it is long enough to be the text.

        A specification that passes its checks becomes the project's spec for ``verify_eflint``;
        one that needs review is returned but never replaces it. Replacing the stored spec revises
        the project like an import or edit does (``reviseDescription`` with changed semantics), so
        earlier verification no longer applies.
        """
        intent = I.GENERATE_EFLINT
        ref = I.clean_document_ref(slots.get("document_ref") or "")
        text = attachments.get("document") or I.text_after_colon(prose)
        payload: dict = {}
        if use_saved_legal_text:
            source = "your text"  # read from the project together with the snapshot, below
        elif text:
            payload["text"], source = text, "your text"
        elif ref:
            doc = self._resolve_document(project, intent, ref)
            if isinstance(doc, CoordinatorResponse):
                return doc
            payload["document_id"], source = doc["doc_id"], f"'{doc['title']}'"
            payload.setdefault("title", doc["title"])
        else:
            text = I.description_in_command(prose)
            if not text:
                return self._reply(project, intent, needs_input=True, reply=(
                    "To generate eFLINT I need the regulation: paste it in a ```regulation block, write it after "
                    "a colon ('Generate eFLINT: ...'), or name a document from the library ('generate eFLINT "
                    "from <title or id>')."))
            payload["text"], source = text, "your text"
        if slots.get("title"):
            payload["title"] = slots["title"]
        if attachments.get("eflint"):
            payload["base_spec"] = attachments["eflint"]
        before = None
        with self._locked(project) if project else nullcontext():  # inputs read with the snapshot
            if project:
                project = self._load(project.user_id, project.id)
                if project is None:
                    return self._no_project(intent)
                if expected_revisions is not None:  # the editor's view, checked where inputs are read
                    self._expect_revisions(project, expected_revisions)
                if project.state == "RETIRED":
                    return self._refused(project, intent, "Cannot replace the specification in a retired project.")
                if use_saved_legal_text:
                    payload["text"] = project.legal_text
                if project.description.strip():
                    payload["domain_context"] = project.description
                before = self._inputs_snapshot(project)
        if use_saved_legal_text and not (payload.get("text") or "").strip():
            return self._reply(project, intent, needs_input=True, reply="Save legal text first.")

        result = self._invoke(intent, payload, project)
        if result is None:
            return self._reply(project, intent, needs_input=True, reply="The eFLINT generator agent is not available.")
        out = result.output or {}
        spec = (out.get("files") or {}).get("spec.eflint") if result.ok else None
        if not result.ok:
            reply = f"The eFLINT specification could not be generated from {source}: {result.error}"
            summary = f"eFLINT generation failed: {result.error}"
        else:
            reply = f"Generated an eFLINT specification from {source}: {_check_summary(out)}."
            summary = f"Generated eFLINT specification ({out.get('status')}, run {result.artifacts_ref})"
            if out.get("status") != "succeeded":
                reply += " It needs review, so I did not store it as the project's specification." + _top_errors(out)
        if project:
            with self._locked(project):
                latest = self._load(project.user_id, project.id)
                if latest is None:
                    return self._no_project(intent)
                project = latest
                applies = bool(self.handoff and spec and out.get("status") == "succeeded")
                if applies and self._inputs_snapshot(project) != before:
                    self._note(project, intent, result, "Generated eFLINT not applied: project changed during generation")
                    self.store.save(project)
                    return self._reply(project, intent, agent_result=result, needs_input=True,
                                       reply=_not_applied("eFLINT specification", result))
                if applies:
                    had_rules = self.handoff.load(project.id, H.QUALIFICATION)
                    reply += " It is now the project's specification, ready for eFLINT verification."
                    if H.normalized(self.handoff.load(project.id, H.EFLINT)) != H.normalized(spec):
                        self.handoff.save(project.id, H.EFLINT, spec)
                        self.handoff.invalidate_after_edit(project.id, H.EFLINT)
                        revised = self._apply(project, intent, "reviseDescription", semantics_changed=True,
                                              agent=result.agent, summary="Replaced eFLINT specification")
                        if revised.invalidated:
                            reply += " Earlier verification no longer applies."
                    if had_rules:
                        reply += " Check that the project's qualification rules still match its acts and events."
                self._note(project, intent, result, summary)
                self.store.save(project)
        return self._reply(project, intent, reply=reply, agent_result=result,
                           needs_input=not result.ok or out.get("status") != "succeeded")

    def _validate_eflint(self, project: Project | None, attachments: dict) -> CoordinatorResponse:
        """Check a pasted specification, or the project's, without changing what is stored."""
        intent = I.VALIDATE_EFLINT
        source, origin = attachments.get("eflint"), "The attached"
        if not source and project and self.handoff:
            source, origin = self.handoff.load(project.id, H.EFLINT), "The project's"
        if not source:
            return self._reply(project, intent, needs_input=True, reply=(
                "To validate eFLINT, paste the specification in an ```eflint block or open a project that has one."))
        result = self._invoke(intent, {"eflint": source}, project)
        if result is None:
            return self._reply(project, intent, needs_input=True, reply="The eFLINT generator agent is not available.")
        out = result.output or {}
        if not result.ok:
            return self._reply(project, intent, needs_input=True, agent_result=result,
                               reply=f"The eFLINT specification could not be checked: {result.error}")
        verdict = "is valid" if out.get("status") == "succeeded" else "has problems"
        return self._reply(project, intent, agent_result=result, needs_input=out.get("status") != "succeeded",
                           reply=f"{origin} eFLINT specification {verdict}: {_check_summary(out)}.{_top_errors(out)}")

    # --- regulatory documents --------------------------------------------------------------
    def _upload_document(self, project: Project | None, slots: dict, prose: str, attachments: dict) -> CoordinatorResponse:
        """Add a pasted document to the library. Only pasted text: a chat message must not be able
        to make the server read a file from its own disk (the agent's ``path`` input stays with
        trusted callers such as its demo app)."""
        intent = I.UPLOAD_DOCUMENT
        text = attachments.get("document") or I.text_after_colon(prose)
        if not text:
            return self._reply(project, intent, needs_input=True, reply=(
                "To add a document, paste its text in a ```regulation block or after a colon ('Upload this "
                "regulation: ...'). Files (PDF, Markdown) can be uploaded in the regulatory_docs demo app."))
        result = self._invoke(intent, {"text": text, "title": slots.get("title") or _derive_name(text)}, project)
        if result is None:
            return self._docs_unavailable(project, intent)
        if not result.ok:
            return self._docs_failed(project, intent, result, "The document could not be added")
        doc = result.output["document"]
        self._record(project, intent, result, f"Added document '{doc['title']}' ({doc['doc_id']})", runs=False)
        return self._reply(project, intent, agent_result=result, reply=(
            f"Added '{doc['title']}' to the document library (id {doc['doc_id']}, {doc['n_blocks']} blocks). "
            f"Say 'vectorize document {doc['doc_id']}' to make it searchable."))

    def _find_documents(self, project: Project | None, slots: dict) -> CoordinatorResponse:
        intent = I.FIND_DOCUMENTS
        query = (slots.get("query") or "").strip()
        result = self._invoke(intent, {"query": query} if query else {}, project)
        if result is None:
            return self._docs_unavailable(project, intent)
        if not result.ok:
            return self._docs_failed(project, intent, result, "The document library could not be read")
        docs = result.output.get("documents", [])
        if not docs:
            reply = f"No documents match '{query}'." if query else "The document library is empty."
        else:
            matching = f" matching '{query}'" if query else ""
            reply = f"{len(docs)} document(s){matching}:\n" + _document_lines(docs)
        profiles = ", ".join(p["name"] + (" (default)" if p.get("is_default") else "")
                             for p in result.output.get("profiles", []))
        if docs and profiles:
            reply += f"\nVectorization profiles: {profiles}."
        return self._reply(project, intent, reply=reply, agent_result=result)

    def _vectorize_document(self, project: Project | None, slots: dict) -> CoordinatorResponse:
        intent = I.VECTORIZE_DOCUMENT
        doc = self._resolve_document(project, intent, I.clean_document_ref(slots.get("document_ref") or ""))
        if isinstance(doc, CoordinatorResponse):
            return doc
        payload = {"doc_id": doc["doc_id"]}
        if slots.get("profile"):
            payload["profile"] = slots["profile"]
        result = self._invoke(intent, payload, project)
        if result is None:
            return self._docs_unavailable(project, intent)
        if not result.ok:
            return self._docs_failed(project, intent, result, f"'{doc['title']}' could not be vectorized")
        v = result.output["vectorization"]
        self._record(project, intent, result, f"Vectorized '{doc['title']}' into {v['collection']}", runs=False)
        return self._reply(project, intent, agent_result=result, reply=(
            f"Vectorized '{doc['title']}': {v['points_upserted']} chunks in collection '{v['collection']}' "
            f"(cluster {v['cluster']}, model {v['embedding_model']}). You can now search it."))

    def _list_vectorized(self, project: Project | None, slots: dict) -> CoordinatorResponse:
        intent = I.LIST_VECTORIZED
        result = self._invoke(intent, {"profile": slots["profile"]} if slots.get("profile") else {}, project)
        if result is None:
            return self._docs_unavailable(project, intent)
        if not result.ok:
            return self._docs_failed(project, intent, result, "The vectorized documents could not be listed")
        lines = []
        for c in result.output.get("collections", []):
            where = f"{c['collection']} (cluster {c['cluster']})"
            if c.get("error"):
                lines.append(f"{where}: could not be read ({c['error']})")
            else:
                names = ", ".join(f"{d['title']} [{d['chunks']} chunks]" for d in c["documents"]) or "no documents"
                lines.append(f"{where}: {names}")
        return self._reply(project, intent, agent_result=result,
                           reply="\n".join(lines) or "No vectorization profiles are configured.")

    def _search_vectors(self, project: Project | None, slots: dict) -> CoordinatorResponse:
        intent = I.SEARCH_VECTORS
        query = (slots.get("query") or "").strip()
        if not query:
            return self._reply(project, intent, needs_input=True, reply=(
                "What should I search the regulatory documents for? For example: 'search the regulations "
                "for data retention'."))
        payload: dict = {"query": query}
        for slot in ("profile", "limit"):
            if slots.get(slot):
                payload[slot] = slots[slot]
        result = self._invoke(intent, payload, project)
        if result is None:
            return self._docs_unavailable(project, intent)
        if not result.ok:
            return self._docs_failed(project, intent, result, "The search could not be completed")
        hits = result.output.get("hits", [])
        if not hits:
            return self._reply(project, intent, agent_result=result, reply=(
                f"No passages found for '{query}' in collection '{result.output.get('collection')}'. "
                "Has a document been vectorized with this profile?"))
        return self._reply(project, intent, agent_result=result,
                           reply=f"Top {len(hits)} passage(s) for '{query}':\n" + _hit_lines(hits))

    def _resolve_document(self, project: Project | None, intent: str, ref: str) -> dict | CoordinatorResponse:
        """The one library record a reference (id, title, or nothing) means; else a question."""
        result = self._invoke(I.FIND_DOCUMENTS, {"query": ref} if ref else {}, project)
        if result is None:
            return self._docs_unavailable(project, intent)
        if not result.ok:
            return self._docs_failed(project, intent, result, "The document library could not be read")
        docs = result.output.get("documents", [])
        docs = [d for d in docs if ref.lower() in (d["doc_id"], d["title"].lower())] or docs
        if len(docs) == 1:
            return docs[0]
        if not docs:
            reply = f"No document in the library matches '{ref}'." if ref else "The document library is empty."
            reply += " Paste the text in a ```regulation block to add one."
        else:
            reply = "Which document do you mean?\n" + _document_lines(docs)
        return self._reply(project, intent, reply=reply, needs_input=True, agent_result=result)

    def _docs_unavailable(self, project: Project | None, intent: str) -> CoordinatorResponse:
        return self._reply(project, intent, needs_input=True, reply="The regulatory documents agent is not available.")

    def _docs_failed(self, project: Project | None, intent: str, result: AgentResult, what: str) -> CoordinatorResponse:
        return self._reply(project, intent, needs_input=True, agent_result=result, reply=f"{what}: {result.error}")

    # --- capability discovery --------------------------------------------------------------
    def compare(self, project: Project | None, intent: str, *, refs: list[str] | None = None,
                explain: bool = False) -> CoordinatorResponse:
        """Compare two of the project's models: ``refs``, else its last two of that kind."""
        list_intent, label = COMPARABLE[intent]
        if project is None:
            return self._no_project(intent)
        agent = self.registry.get_for_intent(intent)
        if agent is None:
            return self._reply(project, intent, needs_input=True, reply=f"No agent is available to compare {label}.")
        if refs is None:
            listed = agent.invoke(AgentRequest(intent=list_intent, project_id=project.id, correlation_id=uuid.uuid4().hex))
            if not listed.ok:
                return self._reply(project, intent, needs_input=True, agent_result=listed,
                                   reply=f"The {label} could not be listed: {listed.error}")
            stored = {row["ref"] for row in listed.output["models"]}
            refs = [ref for ref in dict.fromkeys(project.runs) if ref in stored][-2:]
            if len(refs) < 2:
                return self._reply(project, intent, needs_input=True,
                                   reply=f"This project does not have two {label} to compare yet.")
        elif not set(refs) <= set(project.runs):  # a project's user sees no models of others
            return self._reply(project, intent, needs_input=True, reply=f"Those are not {label} of this project.",
                               agent_result=AgentResult(agent="coordinator", intent=intent, status=JobStatus.failed,
                                                        error_code="not_found",
                                                        error=f"Those are not {label} of this project."))
        result = self._invoke(intent, {"refs": refs, "explain": explain}, project)
        if not result.ok:
            return self._reply(project, intent, needs_input=True, agent_result=result,
                               reply=f"The {label} could not be compared: {result.error}")
        comparison = result.output["comparison"]
        if comparison["identical"]:
            reply = f"The two {label} ({refs[0]} and {refs[1]}) are the same."
        else:
            words = {"matched": "the same", "different": "different", "only_a": "only in A", "only_b": "only in B"}
            lines = [f"- {part}: " + ", ".join(f"{n} {words.get(status, status)}" for status, n in counts.items() if n)
                     for part, counts in comparison["summary"].items() if any(counts.values())]
            reply = f"Compared the {label} A ({refs[0]}) and B ({refs[1]}):\n" + "\n".join(lines)
        if "explanation" in result.output:
            reply += "\n" + result.output["explanation"]["summary"]
        return self._reply(project, intent, reply=reply, agent_result=result)

    def _capabilities_text(self) -> str:
        lines = "\n".join(f"- {c.intent.replace('_', ' ')} ({c.agent}): {c.description}"
                          for c in self.registry.capabilities())
        return ("I can manage your projects (new, open, list, find, status, revise, delete)"
                + (" and call these agents:\n" + lines if lines else "."))

    def _route_registered(self, project: Project | None, intent: str, slots: dict, prose: str,
                          attachments: dict, bpmn_xml: str | None) -> CoordinatorResponse:
        """Route an intent that has an agent but no dedicated handler, so that registering an agent
        in ``config/agents.json`` is enough to reach it. The agent gets the message and the slots,
        and validates them itself. No lifecycle change: that needs a dedicated handler."""
        payload = {**slots, "text": prose}
        if attachments:
            payload["attachments"] = attachments
        if bpmn_xml:
            payload["bpmn_xml"] = bpmn_xml
        result = self._invoke(intent, payload, project)
        label = intent.replace("_", " ")
        if result is None:  # the registry knows the intent but its agent is not loaded
            return self._reply(project, intent, needs_input=True, reply=f"No agent is available for '{label}'.")
        if not result.ok:
            reply, summary = f"'{label}' failed: {result.error}", f"{label} failed: {result.error}"
        else:
            detail = (result.output or {}).get("summary")
            reply = summary = f"{result.agent} completed '{label}'" + (f": {detail}" if detail else ".")
        self._record(project, intent, result, summary)
        return self._reply(project, intent, reply=reply, agent_result=result, needs_input=not result.ok)

    # --- helpers ---------------------------------------------------------------
    def _invoke(self, intent: str, payload: dict, project: Project | None) -> AgentResult | None:
        """Call the agent serving ``intent``; None when no such agent is available."""
        agent = self.registry.get_for_intent(intent)
        if agent is None:
            return None
        return agent.invoke(AgentRequest(intent=intent, project_id=project.id if project else None,
                                         correlation_id=uuid.uuid4().hex, payload=payload))

    def _record(self, project: Project | None, intent: str, result: AgentResult, summary: str, *,
                runs: bool = True, record_failed_run: bool = False) -> None:
        """Append an agent call (and its run) to the *stored* project's history and save.

        Only the history entry and run are added: other changes on ``project`` are never saved
        here, so a stale copy cannot overwrite newer work. A deleted project is not recreated.
        Agent calls outside a project (``project is None``) leave no trace in any project."""
        if project is None:
            return
        with self.store.locked(project.user_id, project.id):
            latest = self._load(project.user_id, project.id)
            if latest is None:
                return
            self._note(latest, intent, result, summary, runs=runs, record_failed_run=record_failed_run)
            self.store.save(latest)
        project.history, project.runs, project.updated_at = latest.history, latest.runs, latest.updated_at

    @staticmethod
    def _note(project: Project, intent: str, result: AgentResult, summary: str, *,
              runs: bool = True, record_failed_run: bool = False) -> None:
        """Add an agent call to ``project``'s history in memory; the caller saves it."""
        if runs and result.artifacts_ref and (result.ok or record_failed_run):
            project.runs.append(result.artifacts_ref)
        project.record(HistoryEntry(intent=intent, agent=result.agent, summary=summary))

    @contextmanager
    def _locked(self, project: Project):
        """The project lock, then the hand-off lock: the one order used everywhere."""
        with self.store.locked(project.user_id, project.id), (
                self.handoff.locked(project.id) if self.handoff else nullcontext()):
            yield

    def _inputs_snapshot(self, project: Project) -> tuple:
        """What a slow agent call depends on. Take it in the same locked section in which the
        agent's inputs are read, and compare it again before committing the result."""
        return (project.state, project.description, project.legal_text,
                self.handoff.snapshot(project.id) if self.handoff else None)

    def _reply(self, project: Project | None, intent: str, *, reply: str, needs_input: bool = False,
               agent_result: AgentResult | None = None) -> CoordinatorResponse:
        """A response that may or may not concern a project."""
        if project is None:
            return CoordinatorResponse(reply=reply, intent=intent, needs_input=needs_input, agent_result=agent_result)
        return CoordinatorResponse(
            reply=reply, intent=intent, project=project.ref(), state=project.state,
            allowed_actions=self.machine.allowed_actions(project.state),
            needs_input=needs_input, agent_result=agent_result,
        )


    def _create_project(self, user_id: str, name: str | None, description: str) -> Project:
        pid = uuid.uuid4().hex[:12]
        project = Project(
            id=pid,
            user_id=user_id,
            name=name or _derive_name(description),
            description=description,
            state=self.machine.initial_state,
        )
        self.store.create(project)
        return project

    def _apply(self, project: Project, intent: str, action: str, *, semantics_changed: bool = False, agent: str | None = None, summary: str = ""):
        tr = self.machine.apply(project.state, action, semantics_changed=semantics_changed)
        project.record(HistoryEntry(
            intent=intent, action=action, agent=agent,
            from_state=tr.from_state, to_state=tr.to_state, summary=summary,
        ))
        project.state = tr.to_state
        return tr

    def _load(self, user_id: str, pid: str | None) -> Project | None:
        if not pid:
            return None
        try:
            return self.store.get(user_id, pid)
        except ProjectNotFoundError:
            return None

    def _ok(self, project: Project, intent: str, reply: str) -> CoordinatorResponse:
        return self._reply(project, intent, reply=reply)

    def _refused(self, project: Project, intent: str, reply: str) -> CoordinatorResponse:
        return self._reply(project, intent, reply=reply, needs_input=True)

    def _no_project(self, intent: str) -> CoordinatorResponse:
        return CoordinatorResponse(
            reply="I couldn't find that project. Provide a project id or start a new project.",
            intent=intent, needs_input=True,
        )


_ATTACHMENT_FILES = {"eflint": H.EFLINT, "qualification": H.QUALIFICATION, "analysis": H.ANALYSIS,
                     "pnml": H.PNML, "pn": H.PETRI_NET_TEXT}


def _not_applied(what: str, result: AgentResult) -> str:
    """The reply when a slow agent result arrives after its inputs changed."""
    run = f" (run {result.artifacts_ref})" if result.artifacts_ref else ""
    return (f"Saved as draft; project changed. The project changed while the {what} was being generated, "
            f"so the result was not applied. It is kept as a draft{run}; generate again to use the current inputs.")


def _transition_names(physical: dict) -> list[str]:
    """The transition names the verifier will use for a Petri net (computed locally, no service
    call), so a "missing inputs" reply can list them for the qualification rules."""
    try:
        if physical.get("format") == "pnml":
            return normalize_pnml(physical["source"]).transitions
        return pn_transitions(physical["source"])
    except (ValueError, KeyError):
        return []


def _check_summary(output: dict) -> str:
    """The counts of a text_to_eflint check report, in words."""
    s = output.get("summary") or {}
    text = f"{s.get('errors', 0)} error(s), {s.get('warnings', 0)} warning(s)"
    if s.get("scenarios_total"):
        text += f", {s.get('scenarios_passed', 0)}/{s['scenarios_total']} scenarios passed"
    return text


def _top_errors(output: dict, limit: int = 5) -> str:
    errors = [f.get("message", "") for f in output.get("findings", []) if f.get("severity") == "error"]
    return (" Errors: " + "; ".join(errors[:limit]) + ("; …" if len(errors) > limit else "") + ".") if errors else ""


def _document_lines(docs: list[dict]) -> str:
    return "\n".join(f"- {d['title']} (id {d['doc_id']}" + (", vectorized)" if d.get("vectorized") else ")")
                     for d in docs)


def _hit_lines(hits: list[dict], snippet_chars: int = 240) -> str:
    lines = []
    for n, hit in enumerate(hits, 1):
        where = " — ".join(p for p in (hit.get("title"), hit.get("section")) if p) or "?"
        text = " ".join((hit.get("text") or "").split())
        snippet = text[:snippet_chars] + ("…" if len(text) > snippet_chars else "")
        lines.append(f"{n}. {where} (score {hit.get('score', 0):.3f}): {snippet}")
    return "\n".join(lines)


def _derive_name(description: str | None) -> str:
    lines = (description or "").strip().splitlines()
    first_line = lines[0].lstrip("# ").strip() if lines else ""
    if not first_line:
        return "Untitled project"
    return (first_line[:60] + "…") if len(first_line) > 60 else first_line
