"""Standalone HTTP service for the Petriflow generator agent.

    uvicorn agents.petriflow_generator.service:app --port 8220

Serves the shared agent contract (``/agent/manifest``, ``/agent/invoke_sync``, ``/agent/invoke``,
``/agent/jobs/{id}``) plus a typed convenience endpoint ``POST /generate``, and the saved models under ``/models``. Point the coordinator
at it with ``transport: http, base_url: http://localhost:8220`` in ``config/agents.json``.
"""
from __future__ import annotations

import os
import uuid

from fastapi.responses import JSONResponse

from agents.contract import AgentRequest
from agents.contract.service import add_model_routes, make_agent_app, serve

from .agent import (COMPARE_PETRIFLOW, DELETE_PETRIFLOW, GENERATE_PETRIFLOW, GET_PETRIFLOW, LIST_PETRIFLOW,
                    STORE_PETRIFLOW, PetriflowGeneratorHandler)
from .schemas import GenerateRequest, GenerateResponse

_handler = PetriflowGeneratorHandler()
app = make_agent_app("petriflow_generator agent", lambda: _handler)  # shared contract endpoints
add_model_routes(app, lambda: _handler, list_=LIST_PETRIFLOW, get=GET_PETRIFLOW, store=STORE_PETRIFLOW,
                 delete=DELETE_PETRIFLOW, compare=COMPARE_PETRIFLOW)


@app.post("/generate", response_model=GenerateResponse)
def generate(body: GenerateRequest):
    """Typed endpoint. 200 for ``succeeded``, 422 for ``failed``."""
    result = _handler.handle(AgentRequest(intent=GENERATE_PETRIFLOW, payload=body.model_dump(mode="json"),
                                          correlation_id=uuid.uuid4().hex[:12]))
    if not result.output:  # internal error: no typed response to return
        return JSONResponse(status_code=500, content={"detail": result.error})
    return JSONResponse(status_code=200 if result.ok else 422, content=result.output)


def main() -> None:  # pragma: no cover - manual entrypoint
    serve(app, int(os.getenv("PETRIFLOW_PORT", "8220")))


if __name__ == "__main__":  # pragma: no cover
    main()
