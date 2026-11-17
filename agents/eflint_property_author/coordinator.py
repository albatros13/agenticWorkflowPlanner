"""Project-owned property review, acceptance and checking; no lifecycle transitions."""
from __future__ import annotations

import json
import re

from agents.contract import AgentRequest, AgentResult
from agents.contract.base import AgentError
from agents.coordinator import handoff as H
from agents.coordinator.intent import extract_attachments
from agents.eflint_verifier.schemas import ModelInput
from .agent import Draft, Inputs, fingerprint, render

COMMAND = re.compile(r'^\s*(propose|revise|show|validate|accept|check)\s+eflint\s+properties\b(.*)$', re.I | re.S)
BOUND = re.compile(r'\b(?:bound|max[_ -]?states|depth)\s*(?:of|=|:|is)?\s*(\d+)|\b(\d+)\s+steps\b', re.I)


def review_text(out, *, active=False):
    valid = out['validation']['valid']
    status = ('Compilation passed. Ready for review; the property has not been checked yet.' if valid else
              'VALIDATION FAILED. The property has not been checked.\nError: ' +
              str(out['validation'].get('error') or 'No successful compilation result was recorded.'))
    if active:
        status = 'Active property set. Stored compilation: ' + (
            'passed.' if valid else str(out['validation'].get('error') or 'not valid'))
    lines = [f"eFLINT property proposal {out['id']}", status,
             'Original requirements: ' + out['inputs']['requirements'],
             f"Bound: {out['inputs']['options']['max_states']} additional transitions.",
             'Property to check (LTL):\n' + out['ltl'] if out['ltl'] else 'No executable property formula was generated.']
    unresolved = True
    try:
        if out.get('source_kind') == 'manual':
            lines.append('Manual LTL revision. Earlier generated interpretations are provenance, not an explanation of this edited formula.')
            unresolved = not out['ltl'].strip()
        draft = Draft.model_validate(out['draft'])
        unresolved = not draft.properties
        for p in draft.properties:
            lines += [f'{p.id}: {p.requirement}', p.interpretation,
                'Triggerable actions: ' + ('all enabled actions' if p.triggerable_actions is None else ', '.join(p.triggerable_actions) or 'none'),
                'Free fact creation: ' + ('unrestricted enumerable instances' if p.open_facts is None else ', '.join(p.open_facts) or 'none'),
                'Initialization: model statements, then ' + ('the explicit start prefix shown above.' if p.start else 'no additional start prefix.')]
            lines += ['Assumption: ' + a for a in p.assumptions]
        lines += ['Question: ' + q for q in draft.questions]
        if draft.questions and not active:
            lines.append('Open questions do not block acceptance and remain recorded in the proposal.')
    except ValueError:
        if out.get('source_kind') != 'manual':
            lines.append('The generated structure is invalid; revise this saved proposal.')
    lines += ['Compilation checks compatibility, not whether the formula faithfully expresses your requirement.',
        'Finite traces: success holds only within the bound; eventuality failures do not prove impossibility on longer executions.']
    if active:
        lines.append('To check the active properties: Check eFLINT properties')
    elif not out['validation']['valid']:
        lines += [f"To retry compilation: Validate eFLINT properties {out['id']}",
                  'Validation creates a new proposal ID. Review that proposal before accepting it.']
    elif not unresolved:
        lines.append(f"Review, then use: Accept eFLINT properties {out['id']}")
    lines.append(f"To change the interpretation or bound: Revise eFLINT properties {out['id']}: <feedback>")
    return '\n\n'.join(lines)


class PropertyCommands:
    def _property_model(self, project):
        source = self.handoff.load(project.id, H.EFLINT) if self.handoff else None
        if not source:
            raise ValueError('Generate or attach an eFLINT specification first.')
        return ModelInput(language='eflint', source=source).model_dump(mode='json')

    def _property_matches(self, project, record):
        try:
            return bool(project) and record['model_fingerprint'] == fingerprint(self._property_model(project))
        except ValueError:
            return False

    def _property_command(self, user_id, text, project_id):
        prose, attachments = extract_attachments(text)
        match = COMMAND.match(prose)
        if not match:
            return None
        verb, tail = match.groups()
        verb, tail = verb.lower(), tail.strip()
        if verb == 'check' and tail.startswith(':'):
            verb = 'propose'
        requirements, proposal_id, feedback = '', None, ''
        if verb == 'propose':
            requirements = tail.lstrip(':').strip()
        elif not (verb == 'check' and tail in ('', '.')):
            parsed = re.fullmatch(r'([A-Za-z0-9_-]{1,64})\s*\.?\s*(?::\s*(.*))?', tail, re.S)
            if not parsed or (parsed[2] is not None and verb != 'revise'):
                return self._reply(self._load(user_id, project_id), verb + '_eflint_properties', needs_input=True,
                                   reply='Specify a proposal ID; only revision accepts : feedback or changed bounds.')
            proposal_id, feedback = parsed.groups()
        bound = BOUND.search(requirements or feedback or '')
        options = {'max_states': int(bound.group(1) or bound.group(2))} if bound else {}
        return self.property_operation(user_id, project_id, verb, requirements=requirements,
            proposal_id=proposal_id, feedback=feedback or '', options=options, attachments=attachments,
            check_after=True, activate_edit=True)

    def property_operation(self, user_id, project_id, verb, *, requirements='', proposal_id=None,
                           feedback='', options=None, attachments=None, source=None,
                           check_after=False, activate_edit=False):
        attachments, options = attachments or {}, options or {}
        intent = f'{verb}_eflint_properties'
        project = self._load(user_id, project_id)
        old = None
        try:
            if not project or not self.handoff:
                raise ValueError('Select an existing project with shared artifact storage first.')
            agent = self.registry.get_for_intent('propose_eflint_properties')
            if agent is None:
                raise ValueError('The eFLINT property author is unavailable.')
            if attachments.get('eflint'):
                if verb != 'propose':
                    raise ValueError('Use Propose eFLINT properties with an attached specification to review new inputs.')
                if project.state == 'RETIRED':
                    raise ValueError('Cannot replace the specification in a retired project.')
                if attachments['eflint'] != self.handoff.load(project.id, H.EFLINT):
                    if not self.machine.can(project.state, 'reviseDescription'):
                        raise ValueError('The specification cannot be replaced in this project state.')
                    self.handoff.save(project.id, H.EFLINT, attachments['eflint'])
                    self.handoff.invalidate_after_edit(project.id, H.EFLINT)
                    # As for other artifact edits: earlier verification no longer applies.
                    self._apply(project, intent, 'reviseDescription', semantics_changed=True,
                                summary='Replaced spec.eflint with an attached specification')
                    self.store.save(project)
            payload = {}
            accepted = json.loads(self.handoff.load(project.id, H.PROPERTIES_ACCEPTED) or 'null')
            if verb in ('propose', 'manual'):
                if not requirements:
                    raise ValueError('Describe the properties after: Propose eFLINT properties: <requirements>')
                payload['inputs'] = Inputs(model=self._property_model(project), requirements=requirements,
                                           options=options).model_dump(mode='json')
                if verb == 'manual':
                    if proposal_id and proposal_id not in project.runs:
                        raise ValueError('Proposal is not recorded for this project.')
                    payload.update(source=source, proposal_id=proposal_id)
            else:
                if verb == 'check' and not proposal_id:
                    if not accepted:
                        raise ValueError('No accepted property set. Propose properties, review them, then accept the proposal ID.')
                    proposal_id = accepted['proposal_id']
                if not proposal_id:
                    raise ValueError('Specify a proposal ID.')
                shown = agent.invoke(AgentRequest(intent='show_eflint_properties', project_id=project.id,
                                                 payload={'proposal_id': proposal_id}))
                if not shown.ok:
                    raise ValueError(shown.error)
                old = shown.output
                if proposal_id not in project.runs:
                    raise ValueError('Proposal is not recorded for this project.')
                if verb == 'show':
                    active = (accepted == {'proposal_id': old['id'], 'fingerprint': fingerprint(
                        {'inputs': old['inputs'], 'ltl': old['ltl']})}
                        and self.handoff.load(project.id, H.PROPERTIES_LTL) == old['ltl'])
                    review = review_text(old, active=active)
                    if not self._property_matches(project, old):
                        review += '\nThis proposal is stale; propose properties again for the current specification.'
                    return self._reply(project, intent, agent_result=shown, reply=review)
                if not self._property_matches(project, old):
                    raise ValueError('Property proposal is stale: the specification changed. Propose properties again for renewed review.')
                payload = {'proposal_id': proposal_id, 'feedback': feedback or ''}
                if verb == 'revise':
                    if project.state == 'RETIRED':
                        raise ValueError('Cannot edit properties in a retired project.')
                    if not (feedback or '').strip():
                        raise ValueError('Provide revision feedback after the proposal ID and a colon.')
                    inputs = json.loads(json.dumps(old['inputs']))
                    inputs['options'].update(options)
                    payload['inputs'] = inputs
            if verb in ('accept', 'check'):
                if project.state == 'RETIRED' and verb == 'accept':
                    raise ValueError('Cannot accept properties into a retired project.')
                manual = old.get('source_kind', 'generated') == 'manual'
                draft = None if manual else Draft.model_validate(old['draft'])
                if verb == 'accept':
                    if not old['ltl'].strip() or (draft is not None and not draft.properties):
                        raise ValueError('The proposal has no properties. Answer its questions with Revise eFLINT properties first.')
                    if not old['validation']['valid']:
                        error = old['validation'].get('error') or 'No successful compilation result was recorded.'
                        raise ValueError('The proposal has not passed compilation validation.\n'
                            f"Validation error: {error}\n"
                            'This blocks property checking; it is not a counterexample to the property.\n'
                            f"Retry with: Validate eFLINT properties {old['id']}\n"
                            f"Or revise with: Revise eFLINT properties {old['id']}: <feedback>\n"
                            'Both commands create a new proposal ID. Review and accept that new proposal.')
                    if draft is not None and render(draft) != old['ltl']:
                        raise ValueError('The rendered property text differs from the saved proposal. '
                            f"Run Validate eFLINT properties {old['id']}, then review and accept the new proposal ID.")
                approval = {'proposal_id': old['id'], 'fingerprint': fingerprint(
                    {'inputs': old['inputs'], 'ltl': old['ltl']})}
                if not old['validation']['valid']:
                    raise ValueError('The properties have not passed compilation validation.')
                if verb == 'check' and accepted != approval:
                    raise ValueError('This property set has not been accepted. Review it and accept its proposal ID first.')
                if verb == 'check' and self.handoff.load(project.id, H.PROPERTIES_LTL) != old['ltl']:
                    raise ValueError('The active property text changed. Revise the current properties before checking.')
                verifier = self.registry.get_for_intent('verify_eflint')
                if verifier is None:
                    raise ValueError('The eFLINT verifier is unavailable.')
                if verb == 'accept':
                    # Acceptance revalidates the exact reviewed text without another AI call.
                    validation = agent.invoke(AgentRequest(intent='validate_eflint_properties',
                        project_id=project.id, payload={'proposal_id': old['id']}))
                    if not validation.ok or not validation.output['validation']['valid']:
                        raise ValueError(validation.error or validation.output['validation'].get('error') or 'Compilation failed.')
                with self.store.locked(user_id, project.id), self.handoff.locked(project.id):
                    latest = self._load(user_id, project.id)
                    if not self._property_matches(latest, old):
                        raise ValueError('The specification changed during validation. Propose properties again.')
                    project = latest
                    current_approval = json.loads(self.handoff.load(project.id, H.PROPERTIES_ACCEPTED) or 'null')
                    if current_approval != accepted:
                        raise ValueError('The active properties changed during validation. Review again.')
                    if verb == 'accept':
                        if project.state == 'RETIRED':
                            raise ValueError('The project was retired during validation; acceptance was cancelled.')
                        self.handoff.save(project.id, H.PROPERTIES_LTL, old['ltl'])
                        self.handoff.discard(project.id, H.PROPERTIES_RESULT)
                        self.handoff.save(project.id, H.PROPERTIES_ACCEPTED, json.dumps(approval))
                        self._record(project, intent, shown, 'Accepted eFLINT properties ' + old['id'], runs=False)
                        if not check_after:
                            shown.output['activated'] = True
                            return self._reply(project, intent, agent_result=shown,
                                               reply='Properties saved for verification. No check has been run.')
                advice_snapshot = self._counterexample_snapshot(project, standalone=True)
                result = verifier.invoke(AgentRequest(intent='verify_eflint', project_id=project.id, payload={
                    'operation': 'model-check', 'physical': old['inputs']['model'],
                    'analysis': old['ltl'], 'options': {**old['inputs']['options'], 'verbose': True}}))
                latest = self._load(user_id, project.id)
                current_approval = json.loads(self.handoff.load(project.id, H.PROPERTIES_ACCEPTED) or 'null')
                outdated = (not self._property_matches(latest, old) or current_approval != approval
                            or self.handoff.load(project.id, H.PROPERTIES_LTL) != old['ltl'])
                result.output.update(property_proposal_id=old['id'], ltl=old['ltl'], outdated=outdated,
                                     model_fingerprint=old['model_fingerprint'],
                                     property_bound=old['inputs']['options']['max_states'],
                                     checked_inputs={'physical': old['inputs']['model'], 'analysis': old['ltl']},
                                     checked_options=old['inputs']['options'],
                                     property_review=[{'id': p.id, 'requirement': p.requirement,
                                                       'interpretation': p.interpretation} for p in (draft.properties if draft else [])])
                self._remember_counterexample(latest, result, advice_snapshot, standalone=True)
                headline = result.output.get('summary') or result.output.get('verdict', 'No result')
                reply = ('Property checking could not complete: ' + str(result.error) if not result.ok else
                         'Standalone eFLINT properties: ' + headline +
                         '\nThis is a finite-trace check within the reviewed bound, not an unbounded proof.')
                if outdated:
                    reply += '\nOutdated result: the specification changed during checking. Review a new proposal.'
                reply += '\n\nProperty submitted for checking (LTL):\n' + old['ltl']
                self._record(latest, intent, result, reply, record_failed_run=True)
                # Persist the proposal association and outdated flag alongside the project history.
                if latest and current_approval == approval:
                    self.handoff.save(project.id, H.PROPERTIES_RESULT, json.dumps(result.model_dump(mode='json')))
                return self._reply(latest, intent, agent_result=result, reply=reply,
                                   needs_input=outdated or not result.ok or result.output.get('verdict') != 'passed')
            active_edit = (activate_edit and verb == 'revise' and accepted == {
                'proposal_id': old['id'], 'fingerprint': fingerprint({'inputs': old['inputs'], 'ltl': old['ltl']})}
                and self.handoff.load(project.id, H.PROPERTIES_LTL) == old['ltl'])
            snapshot = self.handoff.snapshot(project.id) if active_edit else None
            result = agent.invoke(AgentRequest(intent=intent, project_id=project.id, payload=payload))
            latest = self._load(user_id, project.id)
            if not result.ok:
                return self._reply(latest, intent, agent_result=result, needs_input=True, reply=str(result.error))
            with self.store.locked(user_id, project.id):
                latest = self._load(user_id, project.id)
                if latest:
                    latest.latest_property_proposal = result.artifacts_ref
                    self.store.save(latest)
                    self._record(latest, intent, result, 'eFLINT property proposal ' + result.artifacts_ref)
            if active_edit:
                if (latest is None or latest.state != project.state or latest.description != project.description
                        or self.handoff.snapshot(project.id) != snapshot):
                    return self._reply(latest, intent, agent_result=result, needs_input=True,
                                       reply='The project changed while this edit was running. The revision was saved as a draft.')
                out = result.output
                if not out.get('ltl', '').strip():
                    return self._reply(latest, intent, agent_result=result, needs_input=True,
                                       reply='The edit produced no rendered properties. The active properties are unchanged; the revision was saved as a draft.')
                # Same gate as Accept: only properties that pass compilation validation become active.
                if not out['validation']['valid']:
                    error = out['validation'].get('error') or 'No successful compilation result was recorded.'
                    return self._reply(latest, intent, agent_result=result, needs_input=True,
                                       reply='The edited properties did not pass compilation validation. The active '
                                             f"properties are unchanged; the revision was saved as draft {out['id']}.\n"
                                             f'Validation error: {error}')
                self.handoff.save(project.id, H.PROPERTIES_LTL, out['ltl'])
                self.handoff.save(project.id, H.PROPERTIES_ACCEPTED, json.dumps({
                    'proposal_id': out['id'], 'fingerprint': fingerprint({'inputs': out['inputs'], 'ltl': out['ltl']})}))
                self.handoff.discard(project.id, H.PROPERTIES_RESULT)
                self._record(latest, intent, result, 'Edited active eFLINT properties ' + out['id'], runs=False)
                return self._reply(latest, intent, agent_result=result,
                                   reply='Updated eFLINT properties. Previous property-check results are outdated.')
            reply = review_text(result.output)
            if not self._property_matches(latest, result.output):
                reply += '\nThis proposal is stale because the specification changed during drafting.'
            return self._reply(latest, intent, agent_result=result, needs_input=True, reply=reply)
        except (ValueError, KeyError, AgentError) as exc:
            result = None
            if old is not None:
                result = AgentResult(agent='eflint_property_author', intent=intent, status='failed',
                    output=old, artifacts_ref=old['id'], error=str(exc))
            return self._reply(project, intent, agent_result=result, needs_input=True, reply=str(exc))
