"""The Petriflow generator agent handler (intent ``generate_petriflow``)."""
from __future__ import annotations

import logging
from pathlib import Path

from pydantic import ValidationError

from agents.contract import AgentHandler, AgentManifest, AgentRequest, AgentResult, Capability
from agents.contract.models import JobStatus
from agents.runs import runs_root

from .config import Limits
from .schemas import GenerateRequest, GenerateResponse

log = logging.getLogger(__name__)

AGENT_NAME = "petriflow_generator"
GENERATE_PETRIFLOW = "generate_petriflow"


class PetriflowGeneratorHandler(AgentHandler):
    def __init__(self, *, limits: Limits | None = None, runs_dir: Path | None = None):
        self._limits = limits
        self._runs_dir = runs_dir

    def manifest(self) -> AgentManifest:
        return AgentManifest(
            name=AGENT_NAME,
            version="0.1.0",
            description=("Generate a Petriflow model (an executable Petri net with roles and decision forms, for the "
                         "Netgrif platform) from BPMN 2.0 XML or the text_to_bpmn graph IR. Returns the Petriflow XML "
                         "and whether every run of the process can reach its end."),
            supports_async=False,
            capabilities=[Capability(
                intent=GENERATE_PETRIFLOW,
                description="BPMN XML / IR -> Petriflow model (XML).",
                input_schema=GenerateRequest.model_json_schema(),
                output_schema=GenerateResponse.model_json_schema(),
            )],
        )

    def runs(self) -> Path:
        return runs_root(AGENT_NAME, "PETRIFLOW_RUNS_DIR", self._runs_dir)

    def limits(self) -> Limits:
        return self._limits or Limits.from_env()

    def handle(self, request: AgentRequest) -> AgentResult:
        def fail(error: str, **more) -> AgentResult:
            return AgentResult(agent=AGENT_NAME, intent=request.intent, status=JobStatus.failed, error=error, **more)

        if request.intent != GENERATE_PETRIFLOW:
            return fail(f"Unsupported intent {request.intent!r}; this agent serves {GENERATE_PETRIFLOW!r}.")
        try:
            gen_request = GenerateRequest.model_validate(request.payload)
        except ValidationError as exc:
            return fail("Invalid payload: " + "; ".join(e["msg"] for e in exc.errors()[:5]))

        from .generator import generate  # noqa: PLC0415 - pulls in lxml

        try:
            response = generate(gen_request, limits=self.limits(), runs_dir=self.runs())
        except Exception:  # keep stack traces out of client responses
            log.exception("petriflow generation failed (correlation_id=%s)", request.correlation_id)
            return fail(f"Internal error during Petriflow generation (correlation_id={request.correlation_id}).")

        output = response.model_dump(mode="json")
        if response.status == "failed":
            return fail("; ".join(f"{e.code}: {e.message}" for e in response.errors), output=output)
        return AgentResult(agent=AGENT_NAME, intent=request.intent, status=JobStatus.succeeded,
                           output=output, artifacts_ref=response.petriflow_ref)
