"""Chat review and adoption, with project ownership and stale-input checks."""
import json
import re
from typing import Literal

from pydantic import BaseModel

from agents.contract import AgentRequest
from agents.contract.base import AgentError
from agents.coordinator import handoff as H
from . import CommandHandler

AGENT = 'qualification_proposer'  # key of this agent's entry in Project.agent_refs
RECENT_PROPOSALS = 5  # kept so a saved proposal is still found when the latest one cannot be read


class QualificationConversationRef(BaseModel):
    revision_id: str
    status: Literal['active', 'paused', 'cancelled', 'completed'] = 'active'
    proposal_id: str | None = None
    artifacts_fingerprint: str


def conversation_ref(project):
    """The project's current qualification conversation, or None. Reading never adds an entry."""
    raw = project.agent_refs.get(AGENT, {}).get('conversation')
    return QualificationConversationRef.model_validate(raw) if raw else None


def set_conversation_ref(project, ref):
    """Store ``ref`` on ``project``; the caller saves the project."""
    project.agent_refs[AGENT] = {**project.agent_refs.get(AGENT, {}), 'conversation': ref.model_dump(mode='json')}


def latest_proposal(project):
    """The ID of the project's most recent qualification proposal, or None."""
    return project.agent_refs.get(AGENT, {}).get('latest_proposal')


def recent_proposals(project):
    """IDs of the project's recent qualification proposals, newest first."""
    entry = project.agent_refs.get(AGENT, {})
    return list(entry.get('recent_proposals') or ([entry['latest_proposal']] if entry.get('latest_proposal') else []))


def set_latest_proposal(project, proposal_id):
    """Record the most recent qualification proposal; the caller saves the project."""
    recent = [proposal_id, *(p for p in recent_proposals(project) if p != proposal_id)][:RECENT_PROPOSALS]
    project.agent_refs[AGENT] = {**project.agent_refs.get(AGENT, {}), 'latest_proposal': proposal_id,
                                 'recent_proposals': recent}


def same_inputs(recorded, current):
    """Whether a proposal or conversation was made from these inputs. Only the values this
    coordinator supplies are compared (its own artifacts); the agent echoes them in every
    proposal, conversation revision and accepted record."""
    def values(inputs):
        inputs = inputs or {}
        physical, normative = inputs.get('physical') or {}, inputs.get('normative') or {}
        return (physical.get('format'), physical.get('source'), normative.get('source'),
                inputs.get('context'), inputs.get('regulatory_text'))
    return values(recorded) == values(current)


COMMAND = re.compile('^\\s*(propose qualification rules|show qualification proposal|repair qualification proposal|validate qualification proposal|accept qualification proposal)\\b(.*)$', re.I | re.S)

class QualificationCommands(CommandHandler):
    """Proposal review and adoption. ``chat`` is the conversation handler, wired by the Coordinator."""
    chat = None

    def _activate_qualification(self, project, intent, proposal, summary):
        """Persist an accepted proposal or a direct edit of the active rules."""
        existing = self.handoff.load(project.id, H.QUALIFICATION)
        history = json.loads(self.handoff.load(project.id, 'qualification-history.json') or '[]')
        history.append({'proposal_id': proposal['id'], 'fingerprint': proposal['fingerprint'],
                        'previous_rules': existing})
        self.handoff.save(project.id, 'qualification-history.json', json.dumps(history, indent=2))
        self.handoff.save(project.id, H.QUALIFICATION, proposal['rules_qr'])
        self.handoff.discard(project.id, H.QUALIFICATION_STALE)
        self.handoff.save(project.id, 'qualification-accepted.json', json.dumps({
            'proposal_id': proposal['id'], 'fingerprint': proposal['fingerprint'],
            'inputs': proposal['inputs'], 'rules_fingerprint': H.record_hash(proposal['rules_qr'])}))
        ref = conversation_ref(project)
        if ref and ref.proposal_id == proposal['id']:
            ref.status = 'completed'
            set_conversation_ref(project, ref)
        self._apply(project, intent, 'adoptQualificationRules', summary=summary)
        self.store.save(project)

    def _pending_qualification_reply(self, project):
        """Recognize saved proposals without treating unreviewed rules as active."""
        agent = self.registry.get_for_intent('show_qualification')
        if not project or agent is None:
            return None
        # The recorded references also recognize proposals from earlier sessions; one that cannot
        # be shown (e.g. its run was removed) falls back to the one before it.
        for proposal_id in recent_proposals(project):
            if proposal_id not in project.runs:
                continue
            result = agent.invoke(AgentRequest(intent='show_qualification', project_id=project.id,
                                              payload={'proposal_id': proposal_id}))
            if result.ok:
                break
        else:
            return None
        proposal = result.output
        reply = 'Qualification proposal ' + proposal_id + ' is saved for this project, but has not been accepted. '
        if not same_inputs(proposal['inputs'], self._qualification_inputs(project, proposal['inputs']['regulatory_text'])):
            return reply + 'It is stale because the project inputs changed. Propose qualification rules again.'
        if not proposal['validation']['valid']:
            return reply + 'Its composition has not passed validation. Inspect it with Show qualification proposal ' + proposal_id + '.'
        reply += 'Activate it with: Accept qualification proposal ' + proposal_id + '.'
        draft = proposal['draft']
        if draft['questions'] or any(c['disposition'] == 'unresolved' for c in draft['coverage']):
            reply += ' Open questions do not block acceptance and remain recorded in the proposal.'
        return reply

    def _qualification_inputs(self, project, regulatory_text=''):
        if not self.handoff:
            raise ValueError('Shared model storage is unavailable')
        pnml = self.handoff.load(project.id, H.PNML)
        pn = self.handoff.load(project.id, H.PETRI_NET_TEXT)
        norms = self.handoff.load(project.id, H.EFLINT)
        if not (pnml or pn):
            raise ValueError('Generate a Petri net for this project first')
        if not norms:
            raise ValueError('Generate or supply an eFLINT specification first')
        return {'physical': {'language': 'petri-net', 'format': 'pnml' if pnml else 'pn', 'source': pnml or pn, 'dependencies': {}}, 'normative': {'language': 'eflint', 'format': None, 'source': norms, 'dependencies': {}}, 'context': project.description + ('\nSaved legal text:\n' + project.legal_text if project.legal_text else ''), 'regulatory_text': regulatory_text or project.legal_text}

    def _qualification_command(self, user_id, text, project_id, *, expected_conversation=None):
        """Parse a typed proposal command; :meth:`qualification_operation` does the work."""
        match = COMMAND.match(text)
        if not match:
            return None
        action, tail = match.groups()
        verb = action.split()[0].lower()
        if verb == 'propose':
            project = self._load(user_id, project_id)
            if not project:
                return self._reply(None, 'propose_qualification', needs_input=True, reply='Select an existing project first')
            ref = conversation_ref(project)
            if expected_conversation is not None and ref != expected_conversation:
                return self._reply(project, 'propose_qualification', needs_input=True,
                                   reply='Conversation changed; review the current proposal before approving')
            return self.chat._advance_qualification_conversation(
                project, text, fresh=not ref or ref.status in ('completed', 'cancelled'))
        id_match = re.fullmatch(r'\s*([A-Za-z0-9_-]{1,64})\s*\.?\s*(?::\s*(.*))?', tail, re.S)
        proposal_id, feedback = id_match.groups() if id_match else (None, None)
        return self.qualification_operation(user_id, project_id, verb, proposal_id, feedback=feedback or '',
                                            message=text, expected_conversation=expected_conversation)

    def accept_proposal(self, user_id, project_id, proposal_id, *, expected_conversation=None):
        """Accept the saved proposal ``proposal_id``. Chat approval and the workbench call this
        directly, so acceptance never depends on the wording of a message."""
        return self.qualification_operation(user_id, project_id, 'accept', proposal_id,
                                            expected_conversation=expected_conversation)

    def qualification_operation(self, user_id, project_id, verb, proposal_id, *, feedback='', message=None,
                                expected_conversation=None):
        """Show, repair, validate or accept the saved proposal ``proposal_id``."""
        project = self._load(user_id, project_id)
        intent = 'propose_qualification'
        try:
            if not project:
                raise ValueError('Select an existing project first')
            if expected_conversation is not None and conversation_ref(project) != expected_conversation:
                raise ValueError('Conversation changed; review the current proposal before approving')
            intent = {'show': 'show_qualification', 'repair': 'repair_qualification', 'validate': 'validate_qualification', 'accept': 'accept_qualification'}[verb]
            if verb == 'repair' and project.state == 'RETIRED':
                raise ValueError('Cannot edit rules in a retired project')
            agent = self.registry.get_for_intent('propose_qualification')
            if agent is None:
                raise ValueError('The qualification proposer is unavailable.')
            payload = {}
            if not proposal_id:
                raise ValueError('Specify a proposal ID; repair may include : clarification')
            old_result = agent.invoke(AgentRequest(intent='show_qualification', project_id=project.id, payload={'proposal_id': proposal_id}))
            if not old_result.ok:
                raise ValueError(old_result.error)
            old = old_result.output
            if proposal_id not in project.runs:
                raise ValueError('Proposal is not recorded for this project')
            if verb == 'accept' and feedback and feedback.strip():
                ref = conversation_ref(project)
                if ref and ref.proposal_id == proposal_id and ref.status in ('active', 'paused'):
                    return self.chat._advance_qualification_conversation(project, message or feedback)
                return self.qualification_operation(user_id, project.id, 'repair', proposal_id, feedback=feedback)
            payload.update(proposal_id=proposal_id, feedback=feedback or '')
            source = old['inputs']['regulatory_text']
            if verb != 'show':
                inputs = self._qualification_inputs(project, source)
                if old and not same_inputs(old['inputs'], inputs):
                    raise ValueError('Proposal is stale; propose again with the current models')
                payload['inputs'] = inputs
            if verb == 'accept':
                if project.state == 'RETIRED':
                    raise ValueError('Cannot adopt rules into a retired project')
                if not old['rules_qr'].strip():
                    raise ValueError('No justified rules; answer the questions first.')
                with self.store.locked(user_id, project.id), self.handoff.locked(project.id):
                    latest = self._load(user_id, project.id)
                    if latest is None or latest.model_dump() != project.model_dump():
                        raise ValueError('Project or conversation changed; review the current proposal again')
                    if expected_conversation is not None:
                        self.chat._check_conversation_inputs(project, old)
                    before = project.model_dump(mode='json')
                    snapshot = self.handoff.snapshot(project.id)
                validation = agent.invoke(AgentRequest(intent='validate_qualification', project_id=project.id, payload=payload))
                if not validation.ok or not validation.output['validation']['valid']:
                    raise ValueError(validation.error or validation.output['validation'].get('error') or 'Composition is not valid')
                with self.store.locked(user_id, project.id), self.handoff.locked(project.id):
                    project = self.store.get(user_id, project.id)
                    if project.model_dump(mode='json') != before or self.handoff.snapshot(project.id) != snapshot:
                        raise ValueError('Project or conversation changed during validation; review the current proposal again')
                    if not same_inputs(old['inputs'], self._qualification_inputs(project, source)):
                        raise ValueError('Models changed during validation; propose again')
                    if project.state == 'RETIRED':
                        raise ValueError('Cannot adopt rules into a retired project')
                    existing = self.handoff.load(project.id, H.QUALIFICATION)
                    accepted = json.loads(self.handoff.load(project.id, 'qualification-accepted.json') or 'null')
                    if (existing == old['rules_qr'] and not self.handoff.load(project.id, H.QUALIFICATION_STALE)
                            and accepted and accepted.get('proposal_id') == old['id']):
                        ref = conversation_ref(project)
                        if ref and ref.proposal_id == old['id'] and ref.status != 'completed':
                            ref.status = 'completed'
                            set_conversation_ref(project, ref)
                            self.store.save(project)
                        return self._reply(project, intent, reply='These qualification rules are already active.')
                    self._activate_qualification(project, intent, old, 'Accepted qualification proposal ' + old['id'])
                    return self._reply(project, intent, reply='Accepted qualification proposal ' + old['id'] + '. Re-verify the process using these rules.')
            accepted = json.loads(self.handoff.load(project.id, 'qualification-accepted.json') or 'null') if self.handoff else None
            active = bool(old and accepted and accepted.get('proposal_id') == old['id']
                          and accepted.get('rules_fingerprint') == H.record_hash(old['rules_qr'])
                          and self.handoff.load(project.id, H.QUALIFICATION) == old['rules_qr'])
            active_edit, before = False, None
            if verb == 'repair' and active:
                with self._locked(project):  # the edit's inputs, read together with the snapshot
                    current = self._load(user_id, project.id)
                    inputs = self._qualification_inputs(current, source) if current else None
                    if current is None or not same_inputs(old['inputs'], inputs):
                        raise ValueError('Proposal is stale; propose again with the current models')
                    payload['inputs'] = inputs
                    accepted = json.loads(self.handoff.load(project.id, 'qualification-accepted.json') or 'null')
                    active_edit = bool(accepted and accepted.get('proposal_id') == old['id']
                                       and accepted.get('rules_fingerprint') == H.record_hash(old['rules_qr'])
                                       and self.handoff.load(project.id, H.QUALIFICATION) == old['rules_qr'])
                    before = self._inputs_snapshot(current) if active_edit else None
            result = agent.invoke(AgentRequest(intent=intent, project_id=project.id, payload=payload))
            latest = self._load(user_id, project.id)
            if not result.ok:
                raise ValueError(result.error)
            if active_edit:
                with self._locked(project):
                    latest = self._load(user_id, project.id)
                    if latest is None:
                        return self._reply(None, intent, agent_result=result, needs_input=True,
                                           reply='The project changed while this edit was running. The revision was saved as a draft.')
                    self._note(latest, intent, result, 'Qualification proposal ' + result.artifacts_ref)
                    set_latest_proposal(latest, result.artifacts_ref)
                    draft_reply = None
                    if self._inputs_snapshot(latest) != before:
                        draft_reply = 'The project changed while this edit was running. The revision was saved as a draft.'
                    elif not result.output.get('rules_qr', '').strip():
                        draft_reply = 'The edit produced no rules. The active rules are unchanged; the revision was saved as a draft.'
                    # Same gate as Accept: only rules that pass composition validation become active.
                    elif not result.output['validation']['valid']:
                        error = result.output['validation'].get('error') or 'Composition is not valid'
                        draft_reply = ('The edited rules did not pass composition validation. The active rules are '
                                       f"unchanged; the revision was saved as draft {result.artifacts_ref}.\n{error}")
                    if draft_reply:
                        self.store.save(latest)
                        return self._reply(latest, intent, agent_result=result, needs_input=True, reply=draft_reply)
                    self._activate_qualification(latest, intent, result.output, 'Edited qualification rules ' + result.artifacts_ref)
                    return self._reply(latest, intent, agent_result=result,
                                       reply='Updated qualification rules. Previous verification is outdated.')
            project = latest
            if verb != 'show' and project:
                with self._locked(project):  # the new reference is saved explicitly, with its history
                    project = self._load(user_id, project.id)
                    if project:
                        set_latest_proposal(project, result.artifacts_ref)
                        self._note(project, intent, result, 'Qualification proposal ' + result.artifacts_ref)
                        self.store.save(project)
            out = result.output
            draft = out['draft']
            reply = 'Qualification proposal ' + out['id'] + '\n\n' + out['rules_qr']
            reply += '\n\nCompilation: ' + ('valid' if out['validation']['valid'] else str(out['validation'].get('error') or 'not valid'))
            reply += '\nThis checks syntax and composition, not whether the interpretation is correct.'
            active_show = verb == 'show' and active
            reply += ('\nThese rules are active.' if active_show else
                      '\nThese rules are saved as a proposal; verification uses them only after acceptance.')
            for i, rule in enumerate(draft['rules'], 1):
                reply += f'\nRule {i}: ' + rule['rationale'] + ' ' + '; '.join(rule['references'])
            for item in draft['coverage']:
                reply += '\n' + item['transition'] + ': ' + item['disposition'] + ' — ' + item['reason']
            for question in draft['questions']:
                reply += '\nQuestion: ' + question
            if draft['questions'] or any(c['disposition'] == 'unresolved' for c in draft['coverage']):
                reply += '\nOpen questions do not block acceptance and remain recorded in the proposal.'
            if out['renamed']:
                reply += '\nNormalized names: ' + json.dumps(out['renamed'])
            reply += '\n\nRepair qualification proposal ' + out['id'] + ': <clarification>'
            if not active_show:
                reply += '\nAccept qualification proposal ' + out['id']
            return self._reply(project, intent, agent_result=result, reply=reply, needs_input=not active_show)
        except (ValueError, KeyError, AgentError) as exc:
            return self._reply(project, intent, reply=str(exc), needs_input=True)

    def _qualification_stale(self, project):
        if not project or not self.handoff:
            return False
        if self.handoff.load(project.id, H.QUALIFICATION_STALE):
            return True
        accepted = self.handoff.load(project.id, 'qualification-accepted.json')
        if not accepted:
            return False
        record = json.loads(accepted)
        rules = self.handoff.load(project.id, H.QUALIFICATION)
        if H.record_hash(rules) != record['rules_fingerprint']:
            return False
        try:
            return not same_inputs(record['inputs'], self._qualification_inputs(project, record['inputs']['regulatory_text']))
        except ValueError:
            return True
