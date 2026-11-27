"""Typed authoring actions and file-backed workbench state, independent of chat routing."""
from __future__ import annotations

import json
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field

from agents.contract import AgentRequest
from agents.contract.base import AgentError
from agents.eflint_verifier.config import VerifierSettings
from agents.eflint_verifier.schemas import VerifyOptions
from . import handoff as H
from .artifacts import RevisionConflict
from .commands.properties import latest_property_proposal
from .commands.qualification import conversation_ref, set_conversation_ref
from .projects.models import HistoryEntry

ARTIFACTS = {'eflint': (H.EFLINT,), 'bpmn': (H.BPMN,), 'petri_net': (H.PNML, H.PETRI_NET_TEXT),
             'ltl': (H.PROPERTIES_LTL,), 'qualification': (H.QUALIFICATION,)}

def project_view(project) -> dict:
    """The project as the existing frontend reads it: the stored fields plus the two agent
    references it expects at the top level. Stored state keeps them in ``agent_refs``."""
    ref = conversation_ref(project)
    return {**project.model_dump(mode='json'), 'qualification_conversation': ref.model_dump(mode='json') if ref else None,
            'latest_property_proposal': latest_property_proposal(project)}


ArtifactKind = Literal['eflint', 'bpmn', 'petri_net', 'ltl', 'qualification']
EditorKind = Literal['legal_text', 'description', 'eflint', 'bpmn', 'petri_net', 'ltl', 'requirements']
RevisionKind = Literal['legal_text', 'description', 'eflint', 'bpmn', 'petri_net', 'ltl', 'qualification', 'conversation', 'property_proposal']


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Action(Strict):
    expected_revisions: dict[RevisionKind, str] = Field(default_factory=dict)


class GenerateAction(Action):
    action: Literal['generate_eflint', 'generate_bpmn', 'translate_bpmn']


class ValidateAction(Action):
    action: Literal['validate_eflint']
    source: str | None = Field(default=None, max_length=2_000_000)


class GenerateProperties(Action):
    action: Literal['generate_properties']
    requirements: str = Field(min_length=1, max_length=100_000)
    options: VerifyOptions = Field(default_factory=VerifyOptions)


class ManualProperties(Action):
    action: Literal['prepare_properties']
    source: str = Field(min_length=1, max_length=2_000_000)
    requirements: str = 'Manually supplied LTL'
    proposal_id: str | None = None
    options: VerifyOptions = Field(default_factory=VerifyOptions)


class ActivateProperties(Action):
    action: Literal['activate_properties']
    proposal_id: str


class CheckProperties(Action):
    action: Literal['check_properties']


class CheckCompliance(Action):
    action: Literal['check_compliance']
    max_states: int = Field(default_factory=lambda: VerifierSettings.from_env().default_max_states,
                            ge=0, le=2_147_483_647)


class QualificationAction(Action):
    action: Literal['qualification']
    command: Literal['start', 'answer', 'pause', 'resume', 'restart', 'cancel', 'accept']
    message: str = Field(default='', max_length=100_000)
    proposal_id: str | None = None


WorkbenchAction = Annotated[Union[GenerateAction, ValidateAction, GenerateProperties, ManualProperties,
    ActivateProperties, CheckProperties, CheckCompliance, QualificationAction], Field(discriminator='action')]


class EditorDraft(Strict):
    source: str = Field(max_length=2_000_000)
    base_revision: str


class WorkbenchPatch(Strict):
    legal_text: str | None = Field(default=None, max_length=2_000_000)
    description: str | None = Field(default=None, max_length=2_000_000)
    drafts: dict[EditorKind, EditorDraft | None] = Field(default_factory=dict)
    expected_revisions: dict[RevisionKind, str] = Field(default_factory=dict)
    expected_draft_revision: str | None = None


class WorkbenchCommands:
    def _workbench_document(self, project):
        return json.loads(self.handoff.load(project.id, H.WORKBENCH) or '{}')

    def _save_workbench_document(self, project, doc):
        self.handoff.save(project.id, H.WORKBENCH, json.dumps(doc, ensure_ascii=False))

    def artifact(self, project, kind):
        if kind not in ARTIFACTS:
            raise ValueError('Unknown artifact kind')
        filename, source = next(((name, self.handoff.load(project.id, name)) for name in ARTIFACTS[kind]
            if self.handoff and self.handoff.load(project.id, name) is not None), (ARTIFACTS[kind][0], None))
        doc = self._workbench_document(project) if self.handoff else {}
        generated = doc.get('generated', {}).get(kind)
        origin = doc.get('origins', {}).get(kind, 'existing / imported')
        if generated and H.normalized(generated.get('source')) != H.normalized(source):
            origin = 'imported / edited'
        return {'kind': kind, 'filename': filename, 'source': source, 'revision': H.revision(source), 'origin': origin}

    def revisions(self, project):
        return {**{kind: self.artifact(project, kind)['revision'] for kind in ARTIFACTS},
                'legal_text': H.revision(project.legal_text), 'description': H.revision(project.description),
                'conversation': conversation_ref(project).revision_id if conversation_ref(project) else 'absent',
                'property_proposal': latest_property_proposal(project) or 'absent'}

    def _expect_revisions(self, project, expected):
        actual = self.revisions(project)
        if any(actual.get(kind) != value for kind, value in expected.items()):
            raise RevisionConflict('Saved inputs changed. Refresh and review them; your draft is preserved.')

    def workbench(self, user_id, project_id):
        project = self.store.get(user_id, project_id)
        if not self.handoff:
            raise ValueError('Shared artifact storage is unavailable.')
        with self.store.locked(user_id, project_id), self.handoff.locked(project_id):
            project = self.store.get(user_id, project_id)
            doc = self._workbench_document(project)
            artifacts = {kind: self.artifact(project, kind) for kind in ARTIFACTS}
            revisions = self.revisions(project)
            for kind, generation in doc.get('generated', {}).items():
                generation['activated'] = bool(generation.get('activated') and generation.get('source')
                    and H.normalized(generation['source']) == H.normalized(artifacts[kind]['source']))
            accepted = json.loads(self.handoff.load(project.id, H.PROPERTIES_ACCEPTED) or 'null')
        proposals = {}
        errors = []
        pid = latest_property_proposal(project) or (accepted or {}).get('proposal_id')
        active = None
        for key, ref in [('property', pid), ('active_property', (accepted or {}).get('proposal_id'))]:
            if ref and ref in project.runs:
                try:
                    result = self._invoke('show_eflint_properties', {'proposal_id': ref}, project)
                    if result and result.ok:
                        proposals[key] = result.output
                        proposals[key]['outdated'] = not self.properties._property_matches(project, result.output)
                        if key == 'active_property':
                            active = result.output
                    else:
                        errors.append(result.error if result else 'Property author unavailable.')
                except AgentError as exc:
                    errors.append(str(exc))
        conversation = None
        if conversation_ref(project):
            try:
                conversation = self.qualification_chat._conversation_result(project).output
                try:
                    self.qualification_chat._check_conversation_inputs(project, conversation)
                    conversation['outdated'] = False
                except ValueError:
                    conversation['outdated'] = True
            except (ValueError, AgentError) as exc:
                errors.append(str(exc))
        norms = bool(artifacts['eflint']['source'])
        net = bool(artifacts['petri_net']['source'])
        rules_current = bool(artifacts['qualification']['source']) and not self.qualification._qualification_stale(project)
        props_current = bool(active and not active['outdated'] and active['validation']['valid']
                             and active['ltl'] == artifacts['ltl']['source'])
        return {'project': project_view(project), 'artifacts': artifacts, 'revisions': revisions,
                'drafts': doc.get('drafts', {}), 'draft_revision': H.revision(json.dumps(doc.get('drafts', {}), sort_keys=True)),
                'generated': doc.get('generated', {}), 'proposals': proposals, 'conversation': conversation,
                'errors': errors, 'default_bound': VerifierSettings.from_env().default_max_states,
                'readiness': {'normative_model': norms, 'physical_model': net,
                    'bpmn_only': bool(artifacts['bpmn']['source']) and not net,
                    'qualification': norms and net, 'qualification_current': rules_current,
                    'properties_current': props_current, 'normative_verification': norms and props_current,
                    'compliance_verification': norms and net and rules_current}}

    def patch_workbench(self, user_id, project_id, patch: WorkbenchPatch):
        project = self.store.get(user_id, project_id)
        if not self.handoff:
            raise ValueError('Shared artifact storage is unavailable.')
        with self.store.locked(user_id, project_id), self.handoff.locked(project_id):
            project = self.store.get(user_id, project_id)
            self._expect_revisions(project, patch.expected_revisions)
            doc = self._workbench_document(project)
            drafts = doc.setdefault('drafts', {})
            if patch.expected_draft_revision is not None and patch.expected_draft_revision != H.revision(json.dumps(drafts, sort_keys=True)):
                raise RevisionConflict('Drafts were changed in another session. Your local buffer is preserved.')
            for field in ('legal_text', 'description'):
                value = getattr(patch, field)
                if value is None or H.normalized(value) == H.normalized(getattr(project, field)):
                    continue
                if project.state == 'RETIRED':
                    raise ValueError('Cannot change source text in a retired project.')
                setattr(project, field, value)
                if field == 'description':
                    self._apply(project, 'save_authoring_text', 'reviseDescription', semantics_changed=True, summary='Saved description')
                self.handoff.invalidate_after_edit(project.id, field)
                ref = conversation_ref(project)
                if ref and ref.status == 'active':
                    ref.status = 'paused'
                    set_conversation_ref(project, ref)
                project.record(HistoryEntry(intent='save_authoring_text', summary='Saved ' + field))
            for kind, draft in patch.drafts.items():
                if draft is None:
                    drafts.pop(kind, None)
                else:
                    drafts[kind] = draft.model_dump()
            self._save_workbench_document(project, doc)
            self.store.save(project)
        return {'revisions': self.revisions(project), 'draft_revision': H.revision(json.dumps(drafts, sort_keys=True))}

    def typed_action(self, user_id, project_id, action):
        response = self._workbench_action(user_id, project_id, action)
        kind = {'generate_eflint': 'eflint', 'generate_bpmn': 'bpmn', 'translate_bpmn': 'petri_net'}.get(action.action)
        result = response.agent_result
        project = self._load(user_id, project_id)
        if kind and project and result:
            out = result.output
            source = {'eflint': (out.get('files') or {}).get(H.EFLINT), 'bpmn': out.get('bpmn_xml'),
                      'petri_net': out.get('pnml')}[kind]
            with self.handoff.locked(project_id):
                doc = self._workbench_document(project)
                activated = bool(source and H.normalized(self.artifact(project, kind)['source']) == H.normalized(source))
                doc.setdefault('generated', {})[kind] = {'source': source, 'run_id': result.artifacts_ref,
                    'activated': activated, 'diagnostics': out.get('validation') or out.get('checks'), 'error': result.error}
                if activated:
                    doc.setdefault('origins', {})[kind] = 'generated from BPMN' if kind == 'petri_net' else 'generated'
                self._save_workbench_document(project, doc)
                out['activated'] = activated
        return response

    def _workbench_action(self, user_id, project_id, action):
        project = self.store.get(user_id, project_id)
        if not self.handoff:
            raise ValueError('Shared artifact storage is unavailable.')
        with self.store.locked(user_id, project_id), self.handoff.locked(project_id):
            project = self.store.get(user_id, project_id)
            self._expect_revisions(project, action.expected_revisions)
            if project.state == 'RETIRED':
                raise ValueError('This project is retired.')
        name = action.action
        # Slow generators re-check the editor's revisions where they read their inputs, so a save
        # from another tab between this check and that read cannot be used unseen.
        expected = action.expected_revisions
        if name == 'generate_eflint':
            if not project.legal_text.strip():
                raise ValueError('Save legal text first.')
            # The generator reads the saved legal text itself, together with its snapshot.
            return self._generate_eflint(project, {}, '', {}, use_saved_legal_text=True, expected_revisions=expected)
        if name == 'generate_bpmn':
            if not project.description.strip():
                raise ValueError('Save a process description first.')
            # The same generation operation supports the workbench after prior checks.
            return self._engineer(user_id, project_id, {}, '', use_saved_description=True, expected_revisions=expected)
        if name == 'translate_bpmn':
            if not self.handoff.load(project_id, H.BPMN):
                raise ValueError('Save BPMN before translating to a Petri net.')
            # Reads the saved BPMN with its snapshot.
            return self._petri_net(user_id, project_id, {}, None, expected_revisions=expected)
        if name == 'validate_eflint':
            return self._validate_eflint(project, {'eflint': action.source} if action.source is not None else {})
        if name == 'generate_properties':
            return self.properties.property_operation(user_id, project_id, 'propose', requirements=action.requirements,
                                            options=action.options.model_dump(exclude_none=True))
        if name == 'prepare_properties':
            return self.properties.property_operation(user_id, project_id, 'manual', source=action.source,
                requirements=action.requirements or 'Manually supplied LTL', proposal_id=action.proposal_id,
                options=action.options.model_dump(exclude_none=True))
        if name == 'activate_properties':
            return self.properties.property_operation(user_id, project_id, 'accept', proposal_id=action.proposal_id)
        if name == 'check_properties':
            return self.properties.property_operation(user_id, project_id, 'check')
        if name == 'check_compliance':
            self.qualification._qualification_inputs(project)
            if not self.handoff.load(project.id, H.QUALIFICATION) or self.qualification._qualification_stale(project):
                raise ValueError('Accept current qualification rules before checking compliance.')
            return self._verify_eflint(user_id, project_id,
                {'operation': 'compliance-check', 'max_states': action.max_states}, {}, None)
        if name == 'qualification':
            ref = conversation_ref(project)
            command = action.command
            if command in ('start', 'restart'):
                if command == 'start' and ref and ref.status in ('active', 'paused'):
                    saved = self.qualification_chat._conversation_result(project)
                    self.qualification_chat._check_conversation_inputs(project, saved.output)
                    self.qualification_chat._conversation_status(project, 'active')
                    return self.qualification_chat._conversation_reply(project, saved)
                self.qualification._qualification_inputs(project)
                return self.qualification_chat._advance_qualification_conversation(project, action.message or 'Discuss qualification mappings.', fresh=True)
            if not ref:
                raise ValueError('Start a qualification dialog first.')
            if command in ('pause', 'cancel'):
                if ref.status not in ('active', 'paused'):
                    raise ValueError('There is no unfinished qualification dialog.')
                self.qualification_chat._conversation_status(project, 'paused' if command == 'pause' else 'cancelled')
                return self._ok(project, 'converse_qualification', 'Qualification dialog ' + command + 'd.')
            saved = self.qualification_chat._conversation_result(project)
            self.qualification_chat._check_conversation_inputs(project, saved.output)
            if command == 'resume':
                if ref.status not in ('active', 'paused'):
                    raise ValueError('Restart the completed or cancelled dialog.')
                self.qualification_chat._conversation_status(project, 'active')
                return self.qualification_chat._conversation_reply(project, saved)
            if command == 'accept':
                if ref.status not in ('active', 'paused'):
                    raise ValueError('Restart the completed or cancelled dialog.')
                if not action.proposal_id or action.proposal_id != ref.proposal_id:
                    raise RevisionConflict('The displayed proposal changed. Review it again.')
                return self.qualification.accept_proposal(user_id, project_id, action.proposal_id,
                                                          expected_conversation=ref)
            if not action.message.strip():
                raise ValueError('Enter an answer or correction.')
            if ref.status not in ('active', 'paused'):
                raise ValueError('Restart the completed or cancelled dialog.')
            return self.qualification_chat._advance_qualification_conversation(project, action.message)
        raise ValueError('Unsupported action')

    def petri_net_preview(self, user_id, project_id, source=None):
        project = self.store.get(user_id, project_id)
        source = source if source is not None else self.handoff.load(project.id, H.PNML)
        if not source:
            raise ValueError('Provide PNML source to preview.')
        agent = self.registry.get_for_intent('generate_petri_net')
        if not agent:
            raise ValueError('The Petri net preview service is unavailable.')
        result = agent.invoke(AgentRequest(intent='preview_petri_net', project_id=project.id,
                                           payload={'source': source, 'name': project.name}))
        if not result.ok:
            raise ValueError(result.error)
        return result.output
