"""Standalone HTTP service for the eFLINT verifier agent.

    uvicorn agents.eflint_verifier.service:app --port 8300

Serves the shared agent contract (``/agent/manifest``, ``/agent/invoke_sync``, ``/agent/invoke``,
``/agent/jobs/{id}``) plus a typed convenience endpoint ``POST /verify``, and the
recorded verifications that belong to no project under ``/verifications``. The external eFLINT
model-checking service it wraps is configured with ``EFLINT_VERIFIER_URL`` (default
``http://127.0.0.1:8100``). Point the coordinator at this wrapper with
``transport: http, base_url: http://localhost:8300`` in ``config/agents.json``.
"""
from __future__ import annotations

import os
import uuid

from fastapi.responses import JSONResponse

from agents.contract import AgentRequest
from agents.contract.service import add_model_routes, make_agent_app, serve

from .agent import (DELETE_VERIFICATION, LIST_VERIFICATION, SHOW_VERIFICATION, VERIFY_EFLINT,
                    EflintVerifierHandler)
from .schemas import VerifyRequest, VerifyResponse

_handler = EflintVerifierHandler()
app = make_agent_app("eflint_verifier agent", lambda: _handler)  # shared contract endpoints
add_model_routes(app, lambda: _handler, list_=LIST_VERIFICATION, get=SHOW_VERIFICATION, delete=DELETE_VERIFICATION,
                 path="/verifications")


@app.post("/verify", response_model=VerifyResponse)
def verify(body: VerifyRequest):
    """Typed endpoint: 200 with the verdict, 502 when the eFLINT service failed or is unreachable."""
    result = _handler.handle(AgentRequest(intent=VERIFY_EFLINT, payload=body.model_dump(mode="json"),
                                          correlation_id=uuid.uuid4().hex[:12]))
    if not result.ok:
        return JSONResponse(status_code=502, content={"detail": result.error, **result.output})
    return JSONResponse(status_code=200, content=result.output)


def main() -> None:  # pragma: no cover - manual entrypoint
    serve(app, int(os.getenv("EFLINT_VERIFIER_PORT", "8300")))


if __name__ == "__main__":  # pragma: no cover
    main()
