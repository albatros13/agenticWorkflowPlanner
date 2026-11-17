"""Project association and freshness for deferred counterexample advice."""
from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime, timezone
from agents.storage import is_safe_id

from agents.contract import AgentRequest
from agents.contract.base import AgentError
from agents.eflint_verifier.advice import EXPLAIN_COUNTEREXAMPLE, ExplainRequest
from . import handoff as H

log = logging.getLogger(__name__)


class CounterexampleCommands:
    def _counterexample_snapshot(self, project, *, standalone=False):
        if not project or not self.handoff:
            return None
        names = (H.EFLINT, H.PROPERTIES_LTL, H.PROPERTIES_ACCEPTED) if standalone else (
            H.EFLINT, H.PNML, H.PETRI_NET_TEXT, H.QUALIFICATION, H.QUALIFICATION_STALE)
        values = [H.revision(self.handoff.load(project.id, name)) for name in names]
        if not standalone:
            values.extend((H.revision(project.description), H.revision(project.legal_text)))
        return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()

    def _remember_counterexample(self, project, result, snapshot, *, standalone=False):
        # Save associations for passes, inconclusive outcomes and execution errors as well.
        run_id = result.output.get('run_id') or result.artifacts_ref
        if not project or not self.handoff or not run_id or snapshot is None or not is_safe_id(run_id):
            return
        outdated = bool(result.output.get('outdated')) or snapshot != self._counterexample_snapshot(
            project, standalone=standalone)
        result.output.update(run_id=run_id, outdated=outdated,
            advice_available=result.ok and any(p.get('outcome') == 'counterexample' for p in result.output.get('properties', [])))
        try:
            self.handoff.save(project.id, f'verification-{run_id}.json', json.dumps({
                'snapshot': snapshot, 'standalone': standalone, 'outdated': outdated,
                'created_at': datetime.now(timezone.utc).isoformat(),
                'result': result.model_dump(mode='json')}))
        except (OSError, ValueError):
            log.warning('Could not associate verification run %s with its project', run_id)

    def verification_runs(self, user_id, project_id, run_id=None):
        project = self.store.get(user_id, project_id)
        if not self.handoff:
            raise ValueError('Shared artifact storage is unavailable.')
        if run_id is not None and (not is_safe_id(run_id) or run_id not in project.runs):
            raise KeyError('Verification not found.')
        agent = self.registry.get_for_intent('verify_eflint')
        rows = []
        for rid in ([run_id] if run_id else reversed(list(dict.fromkeys(project.runs)))):
            meta = json.loads(self.handoff.load(project.id, f'verification-{rid}.json') or 'null')
            if meta is None:
                # Old projects may predate coordinator freshness metadata. Read through the contract.
                if not agent:
                    continue
                result = agent.invoke(AgentRequest(intent='show_verification', project_id=project.id, payload={'run_id': rid}))
                if not result.ok:
                    continue
                saved = result.output
                report = saved['report']
                if report.get('operation') not in ('model-check', 'compliance-check', 'plan', 'explore'):
                    continue
                meta = {'outdated': True, 'created_at': None, 'standalone': report.get('operation') == 'model-check',
                        'result': {'agent': 'eflint_verifier', 'intent': 'verify_eflint',
                                   'status': 'failed' if report.get('error') else 'succeeded', 'output': report,
                                   'error': str(report['error']) if report.get('error') else None,
                                   'artifacts_ref': rid}}
                meta['result']['output']['checked_inputs'] = saved.get('request', {})
            elif not meta.get('result') and agent:
                result = agent.invoke(AgentRequest(intent='show_verification', project_id=project.id, payload={'run_id': rid}))
                if result.ok:
                    meta['result'] = {'output': result.output['report'], 'status': 'succeeded', 'error': None}
            if not meta.get('result'):
                continue
            outdated = bool(meta.get('outdated')) or meta.get('snapshot') != self._counterexample_snapshot(project, standalone=meta['standalone'])
            meta['result']['output']['outdated'] = outdated
            row = {'run_id': rid, 'mode': 'normative' if meta['standalone'] else 'compliance',
                   'outdated': outdated, 'created_at': meta.get('created_at'),
                   'verdict': meta['result']['output'].get('verdict') if meta['result'].get('status') != 'failed' else 'error',
                   'summary': meta['result']['output'].get('summary') or meta['result'].get('error')}
            if run_id:
                return {**row, 'agent_result': meta['result']}
            rows.append(row)
        if run_id:
            raise KeyError('Verification not found.')
        return {'runs': rows}

    def counterexample_advice(self, user_id, project_id, selection: ExplainRequest):
        project = self._load(user_id, project_id)
        if not project or selection.run_id not in project.runs or not self.handoff:
            raise KeyError("Counterexample not found.")
        try:
            saved = json.loads(self.handoff.load(project.id, f"verification-{selection.run_id}.json") or "null")
        except (ValueError, OSError):
            saved = None
        if not saved:
            raise KeyError("Counterexample not found.")
        # Deferred advice belongs to the same verifier. It is an agent capability, not a
        # free-form chat intent (the UI supplies the exact run/property/trace selection).
        agent = self.registry.get_for_intent("verify_eflint")
        output = {"status": "unavailable", "message": "Advice unavailable.", "suggestions": []}
        if agent:
            try:
                result = agent.invoke(AgentRequest(intent=EXPLAIN_COUNTEREXAMPLE, project_id=project.id,
                                                   payload=selection.model_dump()))
                if not result.ok:
                    raise ValueError("Counterexample unavailable for this selection.")
                output = result.output
            except AgentError:
                pass
        # Re-check after the provider call; an edit may have happened while it was running.
        latest = self._load(user_id, project_id)
        output["outdated"] = bool(saved["outdated"]) or saved["snapshot"] != self._counterexample_snapshot(
            latest, standalone=saved["standalone"])
        return output
