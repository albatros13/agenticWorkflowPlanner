"""Standalone HTTP service for the Petri net generator agent.

    uvicorn agents.petri_net_generator.service:app --port 8200

Serves the shared agent contract (``/agent/manifest``, ``/agent/invoke_sync``, ``/agent/invoke``,
``/agent/jobs/{id}``) plus a typed convenience endpoint ``POST /generate``, and the saved nets under ``/models``. Point the coordinator
at it with ``transport: http, base_url: http://localhost:8200`` in ``config/agents.json``.
"""
from __future__ import annotations

import os
import uuid

from fastapi.responses import JSONResponse

from agents.contract import AgentRequest
from agents.contract.service import add_model_routes, make_agent_app, serve

from .agent import (COMPARE_PETRI_NETS, DELETE_PETRI_NET, GENERATE_PETRI_NET, GET_PETRI_NET, LIST_PETRI_NETS,
                    STORE_PETRI_NET, PetriNetGeneratorHandler)
from .schemas import GenerateRequest, GenerateResponse

_handler = PetriNetGeneratorHandler()
app = make_agent_app("petri_net_generator agent", lambda: _handler)  # shared contract endpoints
add_model_routes(app, lambda: _handler, list_=LIST_PETRI_NETS, get=GET_PETRI_NET, store=STORE_PETRI_NET,
                 delete=DELETE_PETRI_NET, compare=COMPARE_PETRI_NETS)


@app.post("/generate", response_model=GenerateResponse)
def generate(body: GenerateRequest):
    """Typed endpoint. 200 for ``succeeded`` / ``needs_clarification``, 422 for ``failed``."""
    result = _handler.handle(AgentRequest(intent=GENERATE_PETRI_NET, payload=body.model_dump(mode="json"),
                                          correlation_id=uuid.uuid4().hex[:12]))
    if not result.output:  # internal error: no typed response to return
        return JSONResponse(status_code=500, content={"detail": result.error})
    return JSONResponse(status_code=200 if result.ok else 422, content=result.output)


def main() -> None:  # pragma: no cover - manual entrypoint
    serve(app, int(os.getenv("PETRI_NET_PORT", "8200")))


if __name__ == "__main__":  # pragma: no cover
    main()
