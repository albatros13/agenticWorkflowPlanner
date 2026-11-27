"""Standalone HTTP service for the qualification proposer agent.

    uvicorn agents.qualification_proposer.service:app --port 8400

Serves the shared agent contract (``/agent/manifest``, ``/agent/invoke_sync``, ``/agent/invoke``,
``/agent/jobs/{id}``). Proposals are validated by the eFLINT verifier configured in
``config/agents.json`` (or the file named by ``AGENTS_CONFIG``): in-process, or over HTTP when its
entry says ``transport: http``. An unavailable verifier fails validation; there is no local
fallback. Point the coordinator at this service with ``transport: http, base_url: ...``.
"""
from __future__ import annotations

import os

from agents.contract import AgentRegistry
from agents.contract.service import make_agent_app
from agents.eflint_verifier.agent import EflintVerifierHandler
from agents.paths import AGENTS_CONFIG

from .agent import QualificationProposer


def create_app(config_path=AGENTS_CONFIG):
    """The service app, with the verifier dependency assembled from the agent configuration."""
    registry = AgentRegistry.from_config(config_path, handlers={"eflint_verifier": EflintVerifierHandler()})
    handler = QualificationProposer(verifier=registry.client("verify_eflint"))
    return make_agent_app("qualification_proposer agent", lambda: handler)


app = create_app()


def main() -> None:  # pragma: no cover - manual entrypoint
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("QUALIFICATION_PROPOSER_PORT", "8400")))


if __name__ == "__main__":  # pragma: no cover
    main()
