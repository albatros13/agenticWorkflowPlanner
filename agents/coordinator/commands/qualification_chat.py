"""Coordinator conversation routing, review display and optimistic advancement."""
from __future__ import annotations

import re

from agents.contract import AgentRequest
from agents.contract.base import AgentError
from agents.coordinator import intent as I
from agents.coordinator.projects.models import HistoryEntry

from agents.coordinator.handoff import record_hash

from . import CommandHandler
from .qualification import (QualificationConversationRef, conversation_ref, same_inputs, set_conversation_ref,
                            set_latest_proposal)


START = re.compile(
    I._LEAD + r'(?:propose|suggest|draft|generate|create|help\s+(?:with|draft|create))\s+'
    r'(?:(?:new|fresh|some|the|these|a|set\s+of)\s+)*qualification\s+rules\b', re.I)
FRESH = re.compile(r'\b(?:start\s+(?:over|again|afresh)|restart|from\s+scratch|fresh\s+(?:start|conversation)|new\s+conversation)\b', re.I)
RESTART = re.compile(I._LEAD + r'(?:start\s+(?:over|again|afresh)|restart)\b', re.I)
CONTROL = re.compile(
    I._LEAD + r'(?P<action>pause|resume|continue|cancel|stop|start\s+over|start\s+again|restart)'
    r'(?:\s+(?:(?:the|this|my|our|a|new)\s+)*(?:qualification(?:\s+rules?)?'
    r'(?:\s+(?:conversation|discussion|proposal))?|conversation|discussion|proposal))?\s*[.!]?\s*$', re.I)
# Deliberately whole-message: approval with ANY corrections must go to the provider.
APPROVAL = re.compile(
    r'\s*(?:yes|approved|(?:(?:yes|okay|ok)[,\s]+)?(?:use|accept|activate|approve)\s+'
    r'(?:these|those|the|this)\s+(?:qualification\s+)?(?:rules|proposal)'
    r'(?:\s+as\s+(?:shown|written|is))?)\s*[.!]?\s*', re.I)


def explicit_other_task(text, registered):
    """Only command-shaped messages interrupt an answer; never keyword classification."""
    prose, _ = I.extract_bpmn_xml(text)
    prose, _ = I.extract_attachments(prose)
    if I.classify_edit(prose):
        return True
    head = prose.partition(':')[0].strip()
    # Direct proposal commands may carry long requirements after a colon.
    if re.match(I._LEAD + r'(?:show|repair|validate|accept)\s+qualification\s+proposal\b', head, re.I):
        return True
    if re.match(I._LEAD + r'(?:propose|show|revise|validate|accept|check)\s+e-?flint\s+properties\b', head, re.I):
        return True
    if len(head.split()) > I._MAX_COMMAND_WORDS:
        return False
    # An explicit command needs a task object ("verify the model"), except short
    # existing commands such as "status". "We verify every application" is an answer.
    if re.match(I._LEAD + r'(?:verify(?:\s+again)?|status|help|capabilities)\s*[.!?]?$', head, re.I):
        return True
    if re.match(I._LEAD + r'(?:new\s+project|start\s+(?:a\s+)?project|'
                r'(?:list|show|find|search|open|resume|continue|delete|remove|create|switch\s+to)\s+'
                r'(?:(?:the|this|my|our|all|a|similar|existing)\s+)*projects?\b|'
                r'(?:revise|update|change|edit)\s+(?:the\s+)?description\b)', head, re.I):
        return True
    if re.match(I._LEAD + r'(?:verify|check|review|generate|create|build|make|model|engineer|convert)\s+'
                r'(?:(?:the|this|my|our|a|an|current|against|using)\s+)*'
                r'(?:model|process|workflow|diagram|bpmn|petri|pnml|e-?flint|qualification|compliance)\b', head, re.I):
        return True
    if I._classify_agent_command(prose, []) is not None:
        return True
    return any(re.match(I._LEAD + r'\s+'.join(map(re.escape, intent.split('_'))) + r'\b', head, re.I)
               for intent in registered if intent not in I.INTENTS)


class QualificationConversationCommands(CommandHandler):
    def __init__(self, *, qualification, registered, **dependencies):
        super().__init__(**dependencies)
        self.qualification = qualification  # proposal review and adoption
        self._registered = registered  # intents that interrupt an answer as explicit tasks

    def _conversation_result(self, project):
        ref = conversation_ref(project)
        if ref.revision_id not in project.runs:
            raise ValueError('Conversation revision is not recorded for this project')
        agent = self.registry.get_for_intent('show_qualification_conversation')
        if agent is None:
            raise ValueError('The qualification proposer is unavailable.')
        result = agent.invoke(AgentRequest(intent='show_qualification_conversation', project_id=project.id,
                                          payload={'revision_id': ref.revision_id}))
        if not result.ok:
            raise ValueError(result.error)
        out = result.output
        if out['id'] != ref.revision_id or out['project_id'] != project.id or out['proposal_id'] != ref.proposal_id:
            raise ValueError('Conversation revision no longer matches this project')
        return result

    def _check_conversation_inputs(self, project, out):
        if not same_inputs(out['inputs'], self.qualification._qualification_inputs(project, out['inputs']['regulatory_text'])):
            raise ValueError('Conversation is stale because the models or context changed. Start over with the current models.')
        if record_hash(self.handoff.snapshot(project.id)) != conversation_ref(project).artifacts_fingerprint:
            raise ValueError('Project artifacts changed since this conversation. Start over with the current models.')

    def _conversation_status(self, project, status):
        with self.store.locked(project.user_id, project.id):
            latest = self._load(project.user_id, project.id)
            if latest is None or latest.model_dump() != project.model_dump():
                raise ValueError('Project or conversation changed; resume the current conversation before retrying')
            ref = conversation_ref(project)
            ref.status = status
            set_conversation_ref(project, ref)
            project.record(HistoryEntry(intent='converse_qualification', summary='Qualification conversation ' + status))
            self.store.save(project)

    def resume(self, user_id, project_id):
        """Reactivate and redisplay the project's unfinished conversation (the classified
        ``show_qualification_conversation`` intent); a reply saying so when there is none."""
        intent = 'converse_qualification'
        project = self._load(user_id, project_id)
        try:
            if project is None:
                raise ValueError('Select an existing project first')
            ref = conversation_ref(project)
            if ref is None or ref.status not in ('active', 'paused'):
                raise ValueError('There is no unfinished qualification conversation. Propose qualification rules to begin.')
            if project.state == 'RETIRED':
                raise ValueError('Cannot discuss qualification rules in a retired project')
            saved = self._conversation_result(project)
            self._check_conversation_inputs(project, saved.output)
            self._conversation_status(project, 'active')
            return self._conversation_reply(project, saved)
        except (ValueError, KeyError, AgentError) as exc:
            return self._reply(project, intent, needs_input=True, reply=str(exc))

    def _qualification_conversation_route(self, user_id, text, project_id):
        project = self._load(user_id, project_id)
        ref = conversation_ref(project) if project else None
        unfinished = ref is not None and ref.status in ('active', 'paused')
        control = CONTROL.match(text)
        qualified_control = control and (ref or re.search(r'qualification', text, re.I))
        start = START.match(text)
        fresh = bool(FRESH.search(text)) and bool(start or qualified_control or
                    (RESTART.match(text) and (unfinished or re.search(r'qualification', text, re.I))))
        fresh = fresh or bool(start and re.search(r'\b(?:new|fresh)\b', start.group(), re.I))
        if not (start or fresh or qualified_control or (unfinished and ref.status == 'active')):
            return None
        intent = 'converse_qualification'
        try:
            if project is None:
                raise ValueError('Select an existing project first')
            action = control['action'].lower() if control else None
            if action in ('pause', 'cancel', 'stop'):
                if not unfinished:
                    raise ValueError('There is no unfinished qualification conversation')
                status = 'paused' if action == 'pause' else 'cancelled'
                self._conversation_status(project, status)
                return self._reply(project, intent, reply=f'Qualification conversation {status}.')
            # Inspecting or explicitly accepting the displayed proposal belongs to
            # this review. Other proposal IDs pause it, so a later "yes" cannot
            # accidentally approve a proposal different from the one just shown.
            direct_review = re.match(r'^\s*(show|accept)\s+qualification\s+proposal\s+([A-Za-z0-9_-]{1,64})\b', text, re.I)
            if unfinished and direct_review and direct_review[2] == ref.proposal_id:
                return self.qualification._qualification_command(user_id, text, project.id, expected_conversation=ref)
            if unfinished and not (start or control or fresh) and explicit_other_task(text, self._registered):
                # The normal explicit handler reloads the project after this save.
                self._conversation_status(project, 'paused')
                return None
            if project.state == 'RETIRED':
                raise ValueError('Cannot discuss qualification rules in a retired project')
            if action in ('resume', 'continue') and not unfinished:
                raise ValueError('There is no unfinished qualification conversation. Propose qualification rules to begin.')
            if unfinished and not fresh:
                saved = self._conversation_result(project)
                self._check_conversation_inputs(project, saved.output)
                # Repeating a bare start request or resuming redisplays the same revision.
                # A request carrying new constraints still advances with the complete message.
                bare_start = bool(start and not text[start.end():].strip(' \t\n.!?'))
                if action in ('resume', 'continue') or bare_start:
                    self._conversation_status(project, 'active')
                    return self._conversation_reply(project, saved)
                if APPROVAL.fullmatch(text) and saved.output['phase'] == 'review':
                    proposal_id = ref.proposal_id
                    if not proposal_id or proposal_id not in project.runs:
                        raise ValueError('No displayed proposal is available for acceptance')
                    return self.qualification.accept_proposal(user_id, project.id, proposal_id, expected_conversation=ref)
            return self._advance_qualification_conversation(project, text, fresh=fresh or not unfinished)
        except (ValueError, KeyError, AgentError) as exc:
            return self._reply(project, intent, needs_input=True, reply=str(exc))

    def _advance_qualification_conversation(self, project, text, *, fresh=False):
        intent = 'converse_qualification'
        agent = self.registry.get_for_intent(intent)
        if agent is None:
            return self._reply(project, intent, needs_input=True, reply='The qualification proposer is unavailable.')
        try:
            old = None if fresh else self._conversation_result(project).output
            if old:
                self._check_conversation_inputs(project, old)
            _, attachments = I.extract_attachments(text)
            source = attachments.get('document', old['inputs']['regulatory_text'] if old else project.legal_text)
            if old and source != old['inputs']['regulatory_text']:
                raise ValueError('Regulatory inputs changed. Start over with the new regulatory text.')
            if not self.handoff:
                raise ValueError('Shared model storage is unavailable')
            with self.store.locked(project.user_id, project.id), self.handoff.locked(project.id):
                latest = self._load(project.user_id, project.id)
                if latest is None or latest.model_dump() != project.model_dump():
                    raise ValueError('Project or conversation changed; resume the current conversation before retrying')
                if old:
                    self._check_conversation_inputs(project, old)
                inputs = self.qualification._qualification_inputs(project, source)
                snapshot = self.handoff.snapshot(project.id)
                before = project.model_dump(mode='json')
            result = agent.invoke(AgentRequest(intent=intent, project_id=project.id, payload={
                'inputs': inputs, 'message': text, 'previous_revision_id': old['id'] if old else None}))
            with self.store.locked(project.user_id, project.id), self.handoff.locked(project.id):
                latest = self._load(project.user_id, project.id)
                if latest is None:
                    return self._no_project(intent)
                if not result.ok:
                    return self._reply(latest, intent, needs_input=True, agent_result=result,
                                       reply=f'{result.error}\nThe conversation is unchanged; you can retry your answer.')
                if latest.model_dump(mode='json') != before or self.handoff.snapshot(project.id) != snapshot:
                    return self._reply(latest, intent, needs_input=True,
                                       reply='The project or conversation changed while this answer was being processed. '
                                             'The current conversation was preserved. Resume it before replying again.')
                out = result.output
                if out['project_id'] != project.id or out['parent_id'] != (old['id'] if old else None) or not same_inputs(out['inputs'], inputs):
                    raise ValueError('Conversation response does not match the requested revision and inputs')
                set_conversation_ref(latest, QualificationConversationRef(
                    revision_id=out['id'], proposal_id=out['proposal_id'], artifacts_fingerprint=record_hash(snapshot)))
                if out['proposal_id']:
                    set_latest_proposal(latest, out['proposal_id'])
                # The new references are saved explicitly: _record only appends history.
                self._note(latest, intent, result, ('Qualification proposal ' if out['proposal_id'] else
                                                  'Qualification conversation ') + out['id'])
                self.store.save(latest)
                return self._conversation_reply(latest, result)
        except (ValueError, KeyError, AgentError) as exc:
            return self._reply(project, intent, needs_input=True, reply=str(exc))

    def _conversation_reply(self, project, result):
        out = result.output
        reply = out['reply']
        if out['phase'] == 'questioning':
            reply += '\n\n' + out['question']
            for item in out['deferred_mappings']:
                reply += '\nUnresolved / omitted: ' + ', '.join(item['transitions']) + ' — ' + item['reason']
        else:
            proposal = out['proposal']
            reply += '\n\nQualification proposal ' + proposal['id']
            reply += '\n\n' + out['review'] + '\n\n```qr\n' + proposal['rules_qr'] + '\n```'
            for n, rule in enumerate(proposal['draft']['rules'], 1):
                reply += f'\nRule {n}: ' + rule['rationale']
            omitted = [c for c in proposal['draft']['coverage'] if c['disposition'] != 'used']
            reply += '\n\nOmitted mappings: ' + ('none.' if not omitted else '')
            for item in omitted:
                reply += '\n' + item['transition'] + ': ' + item['disposition'] + ' — ' + item['reason']
            for question in proposal['draft']['questions']:
                reply += '\nOpen question: ' + question
            validation = proposal['validation']
            reply += '\n\nCompilation: ' + ('valid' if validation['valid'] else
                                             str(validation.get('error') or 'not valid'))
            reply += '\nThis checks syntax and composition, not whether the interpretation is correct.'
            reply += '\nThese rules are saved as a proposal; verification uses them only after acceptance.'
            if proposal['renamed']:
                reply += '\nNormalized names: ' + str(proposal['renamed'])
            if validation['valid'] and proposal['rules_qr'].strip():
                reply += '\nSay “yes, use these rules” to activate this proposal, or describe a correction.'
                reply += '\nAccept qualification proposal ' + proposal['id']
            else:
                reply += '\nThis proposal cannot become active yet. Describe a correction or retry validation.'
        return self._reply(project, 'converse_qualification', reply=reply, needs_input=True, agent_result=result)
