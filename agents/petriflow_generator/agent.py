"""The Petriflow generator agent handler (intent ``generate_petriflow``)."""
from __future__ import annotations

import logging
from pathlib import Path

from pydantic import ValidationError

from agents.contract import AgentHandler, AgentManifest, AgentRequest, AgentResult, Capability
from agents.contract.models import JobStatus
from agents.contract.operations import COMPARE_SCHEMA, REF_SCHEMA, Unavailable, run_operation, text_field, two_sources
from agents.runs import runs_root
from agents.text_to_bpmn.pipeline.config import Settings
from agents.text_to_bpmn.pipeline.llm.base import LLMError
from agents.text_to_bpmn.shaping import default_provider

from .config import Limits
from .schemas import GenerateRequest, GenerateResponse

log = logging.getLogger(__name__)

AGENT_NAME = "petriflow_generator"
GENERATE_PETRIFLOW = "generate_petriflow"
COMPARE_PETRIFLOW = "compare_petriflow"
LIST_PETRIFLOW = "list_petriflow"
GET_PETRIFLOW = "get_petriflow"
STORE_PETRIFLOW = "store_petriflow"
DELETE_PETRIFLOW = "delete_petriflow"  # not advertised, so that chat cannot reach it


class PetriflowGeneratorHandler(AgentHandler):
    """``provider`` is the LLM that explains differences; nothing else here needs one."""

    def __init__(self, *, limits: Limits | None = None, runs_dir: Path | None = None, provider=None):
        self._provider = provider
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
            ),
                Capability(intent=COMPARE_PETRIFLOW, input_schema=COMPARE_SCHEMA,
                           description="Compare two models, saved or as XML; optionally explain the differences."),
                Capability(intent=LIST_PETRIFLOW, description="List the saved models."),
                Capability(intent=GET_PETRIFLOW, description="Read a saved model.", input_schema=REF_SCHEMA),
                Capability(intent=STORE_PETRIFLOW, description="Save a Petriflow model as it is.", input_schema={
                    "type": "object", "properties": {"source": {"type": "string"}, "name": {"type": "string"}},
                    "required": ["source"]}),
            ],
        )

    def runs(self) -> Path:
        return runs_root(AGENT_NAME, "PETRIFLOW_RUNS_DIR", self._runs_dir)

    def limits(self) -> Limits:
        return self._limits or Limits.from_env()

    def handle(self, request: AgentRequest) -> AgentResult:
        def fail(error: str, **more) -> AgentResult:
            return AgentResult(agent=AGENT_NAME, intent=request.intent, status=JobStatus.failed, error=error, **more)

        operation = {COMPARE_PETRIFLOW: self._compare, LIST_PETRIFLOW: self._list, GET_PETRIFLOW: self._get,
                     STORE_PETRIFLOW: self._store, DELETE_PETRIFLOW: self._delete}.get(request.intent)
        if operation:
            return run_operation(AGENT_NAME, request, operation)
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

    # --- saved models ---------------------------------------------------------------------------
    def _list(self, payload: dict) -> dict:
        from .store import list_models  # noqa: PLC0415 - pulls in lxml

        return {"models": list_models(self.runs())}

    def _get(self, payload: dict) -> dict:
        from .store import read_model  # noqa: PLC0415

        ref = text_field(payload, "ref")
        xml, response = read_model(self.runs(), ref)
        return {"ref": ref, "name": response.get("process_name", ""), "source": xml,
                "validation": response.get("validation"), "warnings": response.get("warnings") or [],
                "source_run_id": response.get("source_run_id")}

    def _store(self, payload: dict) -> dict:
        from .uploads import store_petriflow  # noqa: PLC0415

        return {"ref": store_petriflow(text_field(payload, "source"), self.runs(), self.limits(),
                                       name=text_field(payload, "name", required=False))}

    def _delete(self, payload: dict) -> dict:
        from .store import delete_model  # noqa: PLC0415

        ref = text_field(payload, "ref")
        delete_model(self.runs(), ref)
        return {"deleted": ref}

    def _compare(self, payload: dict) -> dict:
        from .compare import compare_petriflow, explain_models  # noqa: PLC0415
        from .model import read_xml  # noqa: PLC0415
        from .store import read_model  # noqa: PLC0415
        from .uploads import check_petriflow  # noqa: PLC0415

        def stored(ref: str):
            xml, response = read_model(self.runs(), ref)
            model = read_xml(xml)
            return model, {"ref": ref, "name": response.get("process_name") or model.title}

        def given(xml: str):
            model, _ = check_petriflow(xml, self.limits())
            return model, {"ref": None, "name": model.title}

        (a, info_a), (b, info_b) = two_sources(payload, stored, given)
        output = {"a": info_a, "b": info_b, "comparison": compare_petriflow(a, b)}
        if payload.get("explain"):
            try:
                provider = self._provider or default_provider()
                output["explanation"] = explain_models(provider, a, b, name_a=info_a["name"], name_b=info_b["name"],
                                                       max_tokens=Settings.from_env().max_tokens)
            except LLMError as exc:
                raise Unavailable(str(exc)) from exc
            output["provider"] = provider.name
        return output
