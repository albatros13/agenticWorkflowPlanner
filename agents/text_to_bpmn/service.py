"""Standalone HTTP service exposing the text->BPMN agent via the REST contract.

Run embedded (the coordinator imports :class:`TextToBpmnHandler` directly) or as its own
process::

    uvicorn agents.text_to_bpmn.service:app --port 8120

Then flip ``config/agents.json`` -> ``transport: http, base_url: http://localhost:8120`` and
the coordinator reaches it over the network with no code change.

The stored models are also available under ``/models``.
"""
from __future__ import annotations

import os

from pydantic import BaseModel, Field

from agents.contract import AgentRequest
from agents.contract.service import add_model_routes, make_agent_app, output_of, serve

from .agent import (CLONE_BPMN, COMPARE_BPMN, DELETE_BPMN, DISCUSS_PROCESS, GET_BPMN, LIST_BPMN, SET_BPMN_VERSION,
                    STORE_BPMN, TextToBpmnHandler)

_handler = TextToBpmnHandler()
app = make_agent_app("text_to_bpmn agent", lambda: _handler)  # shared contract endpoints
add_model_routes(app, lambda: _handler, list_=LIST_BPMN, get=GET_BPMN, store=STORE_BPMN, delete=DELETE_BPMN,
                 compare=COMPARE_BPMN)


class VersionRequest(BaseModel):
    version: int
    base: int | None = Field(default=None, description="refuse (409) unless this is the current version")


class CloneRequest(BaseModel):
    version: int | None = None
    name: str = Field(default="", max_length=200)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)
    version: int | None = Field(default=None, description="refuse (409) unless this is the current version")


def _run(intent: str, body: BaseModel, **payload) -> dict:
    return output_of(_handler.handle(AgentRequest(intent=intent, payload=body.model_dump(exclude_none=True) | payload)))


@app.post("/models/{ref}/version")
def set_version(ref: str, body: VersionRequest) -> dict:
    """Go to a version of the model (undo, redo); returns the model."""
    return _run(SET_BPMN_VERSION, body, ref=ref)


@app.post("/models/{ref}/clone")
def clone_model(ref: str, body: CloneRequest) -> dict:
    return _run(CLONE_BPMN, body, ref=ref)


@app.post("/models/{ref}/chat")
def chat_about_model(ref: str, body: ChatRequest) -> dict:
    """Ask about the model, or ask for a change of it."""
    return _run(DISCUSS_PROCESS, body, run_id=ref)


def main() -> None:  # pragma: no cover - manual entrypoint
    serve(app, int(os.getenv("TEXT_TO_BPMN_PORT", "8120")))


if __name__ == "__main__":  # pragma: no cover
    main()
