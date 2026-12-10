"""The Petri net generator agent handler (intent ``generate_petri_net``).

Validates the payload into a :class:`GenerateRequest`, runs :func:`.generator.generate`, and wraps
the typed response in an :class:`AgentResult`. ``needs_clarification`` is a *successful* agent
result (the agent did its job: it found blocking ambiguities); callers read ``output.status``.

PM4Py is imported lazily (inside :meth:`handle`) so the coordinator can register this handler
without the ``petri_net`` extra installed.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable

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
from .store import delete_net, list_nets, read_net

log = logging.getLogger(__name__)

AGENT_NAME = "petri_net_generator"
GENERATE_PETRI_NET = "generate_petri_net"
COMPARE_PETRI_NETS = "compare_petri_nets"
LIST_PETRI_NETS = "list_petri_nets"
GET_PETRI_NET = "get_petri_net"
STORE_PETRI_NET = "store_petri_net"
DELETE_PETRI_NET = "delete_petri_net"  # not advertised, so that chat cannot reach it


class PetriNetGeneratorHandler(AgentHandler):
    """``provider`` / ``provider_factory`` configure the LLM used for ``input_type=text`` only,
    mirroring :class:`~agents.text_to_bpmn.agent.TextToBpmnHandler`."""

    def __init__(
        self,
        *,
        provider=None,
        provider_factory: Callable[[], object] | None = None,
        limits: Limits | None = None,
        runs_dir: Path | None = None,
    ):
        self._provider = provider
        self._provider_factory = provider_factory or default_provider
        self._limits = limits
        self._runs_dir = runs_dir

    def manifest(self) -> AgentManifest:
        return AgentManifest(
            name=AGENT_NAME,
            version="0.1.0",
            description=(
                "Generate an ordinary workflow Petri net from BPMN 2.0 XML, the text_to_bpmn graph "
                "IR, or a natural-language process description (via a validated process-algebra "
                "IR). Returns PNML, a model summary, assumptions and validation findings; asks for "
                "clarification when essential process semantics are ambiguous."
            ),
            supports_async=False,
            capabilities=[Capability(
                intent=GENERATE_PETRI_NET,
                description="BPMN XML / IR / text -> workflow Petri net (PNML).",
                input_schema=GenerateRequest.model_json_schema(),
                output_schema=GenerateResponse.model_json_schema(),
            ), Capability(intent='preview_petri_net', description='Read-only PNML diagram preview.'),
                Capability(intent=COMPARE_PETRI_NETS, input_schema=COMPARE_SCHEMA,
                           description="Compare two nets, saved or as PNML; optionally explain the differences."),
                Capability(intent=LIST_PETRI_NETS, description="List the saved nets."),
                Capability(intent=GET_PETRI_NET, description="Read a saved net.", input_schema=REF_SCHEMA),
                Capability(intent=STORE_PETRI_NET, description="Save a PNML net as it is.", input_schema={
                    "type": "object", "properties": {"source": {"type": "string"}, "name": {"type": "string"}},
                    "required": ["source"]}),
            ],
        )

    def _runs(self) -> Path:
        return runs_root(AGENT_NAME, "PETRI_NET_RUNS_DIR", self._runs_dir)

    def _fail(self, request: AgentRequest, error: str) -> AgentResult:
        return AgentResult(agent=AGENT_NAME, intent=request.intent, status=JobStatus.failed, error=error)

    def handle(self, request: AgentRequest) -> AgentResult:
        if request.intent == 'preview_petri_net':
            try:
                from .demo.view import parse_pnml, build_view
                source = request.payload.get('source')
                if not isinstance(source, str):
                    raise ValueError('PNML source is required')
                return AgentResult(agent=AGENT_NAME, intent=request.intent,
                    output=build_view(parse_pnml(source), name=request.payload.get('name', '')))
            except (ValueError, ImportError) as exc:
                return self._fail(request, str(exc))
        operation = {COMPARE_PETRI_NETS: self._compare, LIST_PETRI_NETS: self._list, GET_PETRI_NET: self._get,
                     STORE_PETRI_NET: self._store, DELETE_PETRI_NET: self._delete}.get(request.intent)
        if operation:
            return run_operation(AGENT_NAME, request, operation)
        if request.intent != GENERATE_PETRI_NET:
            return self._fail(request, f"Unsupported intent {request.intent!r}; this agent serves "
                                       f"{GENERATE_PETRI_NET!r}.")
        try:
            gen_request = GenerateRequest.model_validate(request.payload)
        except ValidationError as exc:
            return self._fail(request, "Invalid payload: " + "; ".join(e["msg"] for e in exc.errors()[:5]))

        from .generator import generate  # noqa: PLC0415 - pulls in PM4Py

        try:
            response = generate(
                gen_request,
                provider=lambda: self._provider or self._provider_factory(),
                limits=self._limits or Limits.from_env(),
                runs_dir=self._runs(),
            )
        except Exception:  # keep stack traces out of client responses
            log.exception("petri net generation failed (correlation_id=%s)", request.correlation_id)
            return self._fail(request, "Internal error during Petri net generation "
                                       f"(correlation_id={request.correlation_id}).")

        output = response.model_dump(mode="json")
        if response.status == "failed":
            return AgentResult(agent=AGENT_NAME, intent=request.intent, status=JobStatus.failed,
                               output=output, artifacts_ref=response.pnml_ref,
                               error="; ".join(f"{e.code}: {e.message}" for e in response.errors))
        return AgentResult(agent=AGENT_NAME, intent=request.intent, status=JobStatus.succeeded,
                           output=output, artifacts_ref=response.pnml_ref)

    # --- saved nets -----------------------------------------------------------------------------
    def _list(self, payload: dict) -> dict:
        return {"models": list_nets(self._runs())}

    def _get(self, payload: dict) -> dict:
        ref = text_field(payload, "ref")
        pnml, response = read_net(self._runs(), ref)
        return {"ref": ref, "name": response.get("process_name", ""), "source": pnml,
                "validation": response.get("validation"), "warnings": response.get("warnings") or [],
                "source_run_id": response.get("source_run_id")}

    def _store(self, payload: dict) -> dict:
        from .uploads import store_pnml  # noqa: PLC0415 - pulls in PM4Py

        return {"ref": store_pnml(text_field(payload, "source"), self._runs(),
                                  name=text_field(payload, "name", required=False))}

    def _delete(self, payload: dict) -> dict:
        ref = text_field(payload, "ref")
        delete_net(self._runs(), ref)
        return {"deleted": ref}

    def _compare(self, payload: dict) -> dict:
        from .compare import compare_nets, explain_nets  # noqa: PLC0415 - pulls in PM4Py
        from .demo.view import parse_pnml  # noqa: PLC0415

        def stored(ref: str):
            pnml, response = read_net(self._runs(), ref)
            return parse_pnml(pnml), {"ref": ref, "name": response.get("process_name", "")}

        (a, info_a), (b, info_b) = two_sources(
            payload, stored, lambda pnml: (parse_pnml(pnml), {"ref": None, "name": ""}))
        output = {"a": info_a, "b": info_b, "comparison": compare_nets(a, b)}
        if payload.get("explain"):
            try:
                provider = self._provider or self._provider_factory()
                output["explanation"] = explain_nets(provider, a, b, name_a=info_a["name"], name_b=info_b["name"],
                                                     max_tokens=Settings.from_env().max_tokens)
            except LLMError as exc:
                raise Unavailable(str(exc)) from exc
            output["provider"] = provider.name
        return output
