"""Chat review and adoption, with project ownership and stale-input checks."""
import json
import re
from .agent import fingerprint
from agents.contract import AgentRequest
from agents.contract.base import AgentError
from agents.coordinator import handoff as H
from agents.coordinator.intent import extract_attachments
COMMAND = re.compile('^\\s*(propose qualification rules|show qualification proposal|repair qualification proposal|validate qualification proposal|accept qualification proposal)\\b(.*)$', re.I | re.S)

class QualificationCommands:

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
            'inputs': proposal['inputs'], 'rules_fingerprint': fingerprint(proposal['rules_qr'])}))
        ref = project.qualification_conversation
        if ref and ref.proposal_id == proposal['id']:
            ref.status = 'completed'
        self._apply(project, intent, 'adoptQualificationRules', summary=summary)
        self.store.save(project)

    def _pending_qualification_reply(self, project):
        """Recognize saved proposals without treating unreviewed rules as active."""
        agent = self.registry.get_for_intent('show_qualification')
        if not project or agent is None:
            return None
        # Use persisted history so proposals from earlier sessions are recognized too.
        prefix = 'Qualification proposal '
        for entry in reversed(project.history):
            if entry.agent != 'qualification_proposer' or not entry.summary.startswith(prefix):
                continue
            proposal_id = entry.summary[len(prefix):]
            if proposal_id not in project.runs:
                continue
            result = agent.invoke(AgentRequest(intent='show_qualification', project_id=project.id,
                                              payload={'proposal_id': proposal_id}))
            if not result.ok:
                continue
            proposal = result.output
            reply = 'Qualification proposal ' + proposal_id + ' is saved for this project, but has not been accepted. '
            if fingerprint(self._qualification_inputs(project, proposal['inputs']['regulatory_text'])) != proposal['fingerprint']:
                return reply + 'It is stale because the project inputs changed. Propose qualification rules again.'
            if not proposal['validation']['valid']:
                return reply + 'Its composition has not passed validation. Inspect it with Show qualification proposal ' + proposal_id + '.'
            reply += 'Activate it with: Accept qualification proposal ' + proposal_id + '.'
            draft = proposal['draft']
            if draft['questions'] or any(c['disposition'] == 'unresolved' for c in draft['coverage']):
                reply += ' Open questions do not block acceptance and remain recorded in the proposal.'
            return reply
        return None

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
        match = COMMAND.match(text)
        if not match:
            return None
        project = self._load(user_id, project_id)
        intent = 'propose_qualification'
        try:
            if not project:
                raise ValueError('Select an existing project first')
            if expected_conversation is not None and project.qualification_conversation != expected_conversation:
                raise ValueError('Conversation changed; review the current proposal before approving')
            action, tail = match.groups()
            verb = action.split()[0].lower()
            if verb == 'propose':
                ref = project.qualification_conversation
                return self._advance_qualification_conversation(
                    project, text, fresh=not ref or ref.status in ('completed', 'cancelled'))
            intent = {'propose': 'propose_qualification', 'show': 'show_qualification', 'repair': 'repair_qualification', 'validate': 'validate_qualification', 'accept': 'accept_qualification'}[verb]
            if verb == 'repair' and project.state == 'RETIRED':
                raise ValueError('Cannot edit rules in a retired project')
            agent = self.registry.get_for_intent('propose_qualification')
            if agent is None:
                raise ValueError('The qualification proposer is unavailable.')
            payload = {}
            old = None
            if verb != 'propose':
                id_match = re.fullmatch(r'\s*([A-Za-z0-9_-]{1,64})\s*\.?\s*(?::\s*(.*))?', tail, re.S)
                if not id_match:
                    raise ValueError('Specify a proposal ID; repair may include : clarification')
                proposal_id, feedback = id_match.groups()
                old_result = agent.invoke(AgentRequest(intent='show_qualification', project_id=project.id, payload={'proposal_id': proposal_id}))
                if not old_result.ok:
                    raise ValueError(old_result.error)
                old = old_result.output
                if proposal_id not in project.runs:
                    raise ValueError('Proposal is not recorded for this project')
                if verb == 'accept' and feedback and feedback.strip():
                    ref = project.qualification_conversation
                    if ref and ref.proposal_id == proposal_id and ref.status in ('active', 'paused'):
                        return self._advance_qualification_conversation(project, text)
                    return self._qualification_command(user_id,
                        f'Repair qualification proposal {proposal_id}: {feedback}', project.id)
                payload.update(proposal_id=proposal_id, feedback=feedback or '')
            _, attachments = extract_attachments(text)
            source = attachments.get('document', '') if not old else old['inputs']['regulatory_text']
            if verb != 'show':
                inputs = self._qualification_inputs(project, source)
                if old and fingerprint(inputs) != old['fingerprint']:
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
                        self._check_conversation_inputs(project, old)
                    before = project.model_dump(mode='json')
                    snapshot = self.handoff.snapshot(project.id)
                validation = agent.invoke(AgentRequest(intent='validate_qualification', project_id=project.id, payload=payload))
                if not validation.ok or not validation.output['validation']['valid']:
                    raise ValueError(validation.error or validation.output['validation'].get('error') or 'Composition is not valid')
                with self.store.locked(user_id, project.id), self.handoff.locked(project.id):
                    project = self.store.get(user_id, project.id)
                    if project.model_dump(mode='json') != before or self.handoff.snapshot(project.id) != snapshot:
                        raise ValueError('Project or conversation changed during validation; review the current proposal again')
                    if fingerprint(self._qualification_inputs(project, source)) != old['fingerprint']:
                        raise ValueError('Models changed during validation; propose again')
                    if project.state == 'RETIRED':
                        raise ValueError('Cannot adopt rules into a retired project')
                    existing = self.handoff.load(project.id, H.QUALIFICATION)
                    accepted = json.loads(self.handoff.load(project.id, 'qualification-accepted.json') or 'null')
                    if (existing == old['rules_qr'] and not self.handoff.load(project.id, H.QUALIFICATION_STALE)
                            and accepted and accepted.get('proposal_id') == old['id']):
                        ref = project.qualification_conversation
                        if ref and ref.proposal_id == old['id'] and ref.status != 'completed':
                            ref.status = 'completed'
                            self.store.save(project)
                        return self._reply(project, intent, reply='These qualification rules are already active.')
                    self._activate_qualification(project, intent, old, 'Accepted qualification proposal ' + old['id'])
                    return self._reply(project, intent, reply='Accepted qualification proposal ' + old['id'] + '. Re-verify the process using these rules.')
            accepted = json.loads(self.handoff.load(project.id, 'qualification-accepted.json') or 'null') if self.handoff else None
            active = bool(old and accepted and accepted.get('proposal_id') == old['id']
                          and accepted.get('rules_fingerprint') == fingerprint(old['rules_qr'])
                          and self.handoff.load(project.id, H.QUALIFICATION) == old['rules_qr'])
            active_edit = verb == 'repair' and active
            snapshot = self.handoff.snapshot(project.id) if active_edit else None
            result = agent.invoke(AgentRequest(intent=intent, project_id=project.id, payload=payload))
            latest = self._load(user_id, project.id)
            if not result.ok:
                raise ValueError(result.error)
            if active_edit:
                changed = (latest is None or latest.state != project.state or latest.description != project.description
                           or self.handoff.snapshot(project.id) != snapshot)
                self._record(latest, intent, result, 'Qualification proposal ' + result.artifacts_ref)
                if changed:
                    return self._reply(latest, intent, agent_result=result, needs_input=True,
                                       reply='The project changed while this edit was running. The revision was saved as a draft.')
                if not result.output.get('rules_qr', '').strip():
                    return self._reply(latest, intent, agent_result=result, needs_input=True,
                                       reply='The edit produced no rules. The active rules are unchanged; the revision was saved as a draft.')
                # Same gate as Accept: only rules that pass composition validation become active.
                if not result.output['validation']['valid']:
                    error = result.output['validation'].get('error') or 'Composition is not valid'
                    return self._reply(latest, intent, agent_result=result, needs_input=True,
                                       reply='The edited rules did not pass composition validation. The active rules are '
                                             f"unchanged; the revision was saved as draft {result.artifacts_ref}.\n{error}")
                self._activate_qualification(latest, intent, result.output, 'Edited qualification rules ' + result.artifacts_ref)
                return self._reply(latest, intent, agent_result=result,
                                   reply='Updated qualification rules. Previous verification is outdated.')
            project = latest
            if verb != 'show':
                self._record(project, intent, result, 'Qualification proposal ' + result.artifacts_ref)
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
        if fingerprint(rules) != record['rules_fingerprint']:
            return False
        try:
            return fingerprint(self._qualification_inputs(project, record['inputs']['regulatory_text'])) != record['fingerprint']
        except ValueError:
            return True
