"""Project association and freshness for deferred counterexample advice."""
from __future__ import annotations

import hashlib
import json
import logging

from agents.contract import AgentRequest
from agents.contract.base import AgentError
from agents.eflint_verifier.advice import EXPLAIN_COUNTEREXAMPLE, ExplainRequest
from . import handoff as H

log = logging.getLogger(__name__)


class CounterexampleCommands:
    def _counterexample_snapshot(self, project, *, standalone=False):
        if not project or not self.handoff:
            return None
        values = ([self.handoff.load(project.id, name) for name in
                   (H.EFLINT, H.PROPERTIES_LTL, H.PROPERTIES_ACCEPTED)] if standalone
                  else [*self.handoff.snapshot(project.id), project.description])
        return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()

    def _remember_counterexample(self, project, result, snapshot, *, standalone=False):
        if not result.ok or not any(p.get("outcome") == "counterexample"
                                    for p in result.output.get("properties", [])):
            return
        result.output["advice_available"] = False
        run_id = result.output.get("run_id")
        if not project or not self.handoff or not run_id or snapshot is None:
            return
        outdated = bool(result.output.get("outdated")) or snapshot != self._counterexample_snapshot(
            project, standalone=standalone)
        result.output["outdated"] = outdated
        try:
            self.handoff.save(project.id, f"verification-{run_id}.json", json.dumps({
                "snapshot": snapshot, "standalone": standalone, "outdated": outdated}))
            result.output["advice_available"] = True
        except (OSError, ValueError):
            log.warning("Could not associate counterexample run %s with its project", run_id)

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
        agent = self.registry.get_for_intent(EXPLAIN_COUNTEREXAMPLE) or self.registry.get_for_intent("verify_eflint")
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
