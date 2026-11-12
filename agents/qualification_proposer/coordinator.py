"""Chat review and adoption, with project ownership and stale-input checks."""
import json
import re
from .agent import fingerprint
from agents.contract import AgentRequest
from agents.coordinator import handoff as H
from agents.coordinator.intent import extract_attachments
COMMAND = re.compile('^\\s*(propose qualification rules|show qualification proposal|repair qualification proposal|validate qualification proposal|accept qualification proposal)\\b(.*)$', re.I | re.S)

class QualificationCommands:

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
        return {'physical': {'language': 'petri-net', 'format': 'pnml' if pnml else 'pn', 'source': pnml or pn, 'dependencies': {}}, 'normative': {'language': 'eflint', 'format': None, 'source': norms, 'dependencies': {}}, 'context': project.description, 'regulatory_text': regulatory_text}

    def _qualification_command(self, user_id, text, project_id):
        match = COMMAND.match(text)
        if not match:
            return None
        project = self._load(user_id, project_id)
        intent = 'propose_qualification'
        try:
            if not project:
                raise ValueError('Select an existing project first')
            action, tail = match.groups()
            verb = action.split()[0].lower()
            intent = {'propose': 'propose_qualification', 'show': 'show_qualification', 'repair': 'repair_qualification', 'validate': 'validate_qualification', 'accept': 'accept_qualification'}[verb]
            agent = self.registry.get('qualification_proposer')
            payload = {}
            old = None
            if verb != 'propose':
                id_match = re.fullmatch('\\s*([A-Za-z0-9_-]{1,64})\\s*\\.?\\s*(?::\\s*(.*))?', tail, re.S)
                if not id_match:
                    raise ValueError('Specify a proposal ID; repair may include : clarification')
                proposal_id, feedback = id_match.groups()
                old_result = agent.invoke(AgentRequest(intent='show_qualification', project_id=project.id, payload={'proposal_id': proposal_id}))
                if not old_result.ok:
                    raise ValueError(old_result.error)
                old = old_result.output
                if proposal_id not in project.runs:
                    raise ValueError('Proposal is not recorded for this project')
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
                validation = agent.invoke(AgentRequest(intent='validate_qualification', project_id=project.id, payload=payload))
                if not validation.ok or not validation.output['validation']['valid']:
                    raise ValueError(validation.error or validation.output['validation'].get('error') or 'Composition is not valid')
                project = self.store.get(user_id, project.id)
                if fingerprint(self._qualification_inputs(project, source)) != old['fingerprint']:
                    raise ValueError('Models changed during validation; propose again')
                if project.state == 'RETIRED':
                    raise ValueError('Cannot adopt rules into a retired project')
                existing = self.handoff.load(project.id, H.QUALIFICATION)
                if existing == old['rules_qr'] and not self.handoff.load(project.id, H.QUALIFICATION_STALE):
                    return self._reply(project, intent, reply='These qualification rules are already active.')
                history = json.loads(self.handoff.load(project.id, 'qualification-history.json') or '[]')
                history.append({'proposal_id': old['id'], 'fingerprint': old['fingerprint'], 'previous_rules': existing})
                self.handoff.save(project.id, 'qualification-history.json', json.dumps(history, indent=2))
                self.handoff.save(project.id, H.QUALIFICATION, old['rules_qr'])
                self.handoff.discard(project.id, H.QUALIFICATION_STALE)
                self.handoff.save(project.id, 'qualification-accepted.json', json.dumps({'proposal_id': old['id'], 'fingerprint': old['fingerprint'], 'inputs': old['inputs'], 'rules_fingerprint': fingerprint(old['rules_qr'])}))
                self._apply(project, intent, 'adoptQualificationRules', summary='Accepted qualification proposal ' + old['id'])
                self.store.save(project)
                return self._reply(project, intent, reply='Accepted qualification proposal ' + old['id'] + '. Re-verify the process using these rules.')
            result = agent.invoke(AgentRequest(intent=intent, project_id=project.id, payload=payload))
            if not result.ok:
                raise ValueError(result.error)
            if verb != 'show':
                self._record(project, intent, result, 'Qualification proposal ' + result.artifacts_ref)
            out = result.output
            draft = out['draft']
            reply = 'Qualification proposal ' + out['id'] + '\n\n' + out['rules_qr']
            reply += '\n\nCompilation: ' + ('valid' if out['validation']['valid'] else str(out['validation'].get('error') or 'not valid'))
            reply += '\nThis checks syntax and composition, not whether the interpretation is correct.'
            reply += '\nThese rules are saved as a proposal; verification uses them only after acceptance.'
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
            reply += '\n\nRepair qualification proposal ' + out['id'] + ': <clarification>\nAccept qualification proposal ' + out['id']
            return self._reply(project, intent, agent_result=result, reply=reply, needs_input=True)
        except Exception as exc:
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
