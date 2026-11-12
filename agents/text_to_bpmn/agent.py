"""The text->BPMN agent handler.

Runs the staged pipeline (ingest_text -> evidence -> interpret -> terminology -> compile_bpmn),
then packages the result into an :class:`AgentResult`.
"""
from __future__ import annotations

from typing import Callable

from agents.contract import AgentHandler, AgentManifest, AgentRequest, AgentResult, Capability
from agents.contract.models import JobStatus
from agents.runs import matching_run, new_run_id

from .pipeline.config import Settings
from .pipeline.llm.base import LLMError, LLMProvider
from .pipeline.pipeline.artifacts import ArtifactStore
from .pipeline.pipeline.runner import Pipeline
from .runs import runs_dir as default_runs_dir
from .shaping import build_resources, build_validation, select_provider

ENGINEER_PROCESS = "engineer_process"


class TextToBpmnHandler(AgentHandler):
    """Wraps :class:`.pipeline.pipeline.runner.Pipeline` behind the agent contract.

    The agent is configured with its **LLM calling interface**, in priority order:

    * ``provider`` — a concrete :class:`LLMProvider` instance (tests inject
      :class:`ScriptedLLMProvider`; a coordinator may pass an already-resolved one).
    * ``provider_factory`` — a callable ``(Settings) -> LLMProvider`` used to build a
      provider per request. Defaults to :func:`select_provider`, which resolves a real
      api-backed provider (Anthropic/OpenAI) from configuration.

    This keeps model/provider selection out of the pipeline and fully injectable.
    """

    def __init__(
        self,
        *,
        provider: LLMProvider | None = None,
        provider_factory: Callable[[Settings], LLMProvider] | None = None,
        settings: Settings | None = None,
    ):
        self._provider = provider
        self._provider_factory = provider_factory or select_provider
        self._settings = settings

    def manifest(self) -> AgentManifest:
        return AgentManifest(
            name="text_to_bpmn",
            version="0.1.0",
            description="Natural-language process text -> validated BPMN 2.0 (+DMN).",
            supports_async=False,
            capabilities=[
                Capability(
                    intent=ENGINEER_PROCESS,
                    description="Compile a process description into BPMN/DMN with provenance.",
                    input_schema={
                        "type": "object",
                        "properties": {
                            "text": {"type": "string", "minLength": 1},
                            "process_name": {"type": "string"},
                            "current_artifact": {"type": "string"},
                            "run_ids": {"type": "array", "items": {"type": "string"}},
                            "change_instructions": {"type": "string", "minLength": 1},
                        },
                        "anyOf": [{"required": ["text"]},
                                  {"required": ["current_artifact", "run_ids", "change_instructions"]}],
                    },
                )
            ],
        )

    def handle(self, request: AgentRequest) -> AgentResult:
        if request.intent != ENGINEER_PROCESS:
            return AgentResult(
                agent="text_to_bpmn",
                intent=request.intent,
                status=JobStatus.failed,
                error=f"Unsupported intent {request.intent!r}; this agent serves {ENGINEER_PROCESS!r}.",
            )

        text = (request.payload.get("text") or "").strip()
        instructions = (request.payload.get("change_instructions") or "").strip()
        if not text and not instructions:
            return AgentResult(
                agent="text_to_bpmn",
                intent=request.intent,
                status=JobStatus.failed,
                error="payload.text is required and must be non-empty.",
            )
        process_name = request.payload.get("process_name", "")

        settings = self._settings or Settings.from_env()
        try:
            provider = self._provider or self._provider_factory(settings)
        except LLMError as exc:
            return AgentResult(
                agent="text_to_bpmn", intent=request.intent,
                status=JobStatus.failed, error=str(exc),
            )

        run_id = new_run_id()
        # Private per-agent output storage (config/storage.json); RUNS_DIR overrides for tests/ops.
        runs_dir = default_runs_dir()
        store = ArtifactStore.new_run(runs_dir, run_id)
        pipe = Pipeline(provider, store=store, settings=settings)

        try:
            if instructions:
                base = matching_run(runs_dir, request.payload.get("run_ids", []),
                                    request.payload.get("current_artifact", ""), "bpmn.json", wrapped_json=True)
                evidence, process = pipe.revise(ArtifactStore(base), instructions)
            else:
                pipe.ingest_text(text)
                evidence = pipe.extract_evidence()
                process = pipe.interpret(process_name=process_name)
            annotations = pipe.ground_terminology()
            model = pipe.compile_bpmn()
        except Exception as exc:  # surface pipeline/LLM failures
            return AgentResult(
                agent="text_to_bpmn", intent=request.intent, status=JobStatus.failed,
                artifacts_ref=run_id, error=f"{type(exc).__name__}: {exc}",
            )

        output = {
            "run_id": run_id,
            "provider": provider.name,
            "bpmn_xml": model.bpmn_xml,
            "dmn_xml": model.dmn_xml,
            "resources": build_resources(evidence, process, annotations, model),
            "validation": build_validation(model.bpmn_xml, model.dmn_xml),
        }
        if instructions:
            checks = output["validation"]
            output["uncertainties"] = process.uncertainties
            output["status"] = ("succeeded" if checks["bpmn_valid"] and checks["connectivity_ok"]
                                and checks["dmn_valid"] is not False and not process.uncertainties
                                and not any(e.status.value in ("MISSING", "AMBIGUOUS")
                                            for e in [*process.elements, *process.relations])
                                else "needs_review")
            store.save("revision_status", {"status": output["status"]})
        return AgentResult(
            agent="text_to_bpmn", intent=request.intent,
            status=JobStatus.succeeded, output=output, artifacts_ref=run_id,
        )
