"""The text->BPMN agent handler: generates BPMN models (``engineer_process``), compares two of them
(``compare_bpmn``), and answers questions about or changes one (``discuss_process``).

Generation runs the staged pipeline (ingest_text -> evidence -> interpret -> terminology -> compile_bpmn),
then packages the result into an :class:`AgentResult`.
"""
from __future__ import annotations

from typing import Callable

from agents.contract import AgentHandler, AgentManifest, AgentRequest, AgentResult, Capability
from agents.contract.models import JobStatus
from agents.runs import matching_run, new_run_id

from .chat import ChangeFailed, chat
from .compare import InvalidBpmn, compare_bpmn, explain_comparison
from .pipeline.config import Settings
from .pipeline.llm.base import LLMError, LLMProvider
from .pipeline.pipeline.artifacts import ArtifactStore
from .pipeline.pipeline.runner import Pipeline
from .runs import RunNotFoundError, load_model, runs_dir as default_runs_dir
from .versions import VersionConflict, find_version
from .shaping import build_resources, build_validation, select_provider

ENGINEER_PROCESS = "engineer_process"
COMPARE_BPMN = "compare_bpmn"
DISCUSS_PROCESS = "discuss_process"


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
                ),
                Capability(
                    intent=COMPARE_BPMN,
                    description="Compare two BPMN models; optionally explain the differences in words.",
                    input_schema={
                        "type": "object",
                        "properties": {
                            "run_ids": {"type": "array", "items": {"type": "string"},
                                        "minItems": 2, "maxItems": 2},
                            "bpmn_a": {"type": "string", "minLength": 1},
                            "bpmn_b": {"type": "string", "minLength": 1},
                            "explain": {"type": "boolean"},
                        },
                        "anyOf": [{"required": ["run_ids"]}, {"required": ["bpmn_a", "bpmn_b"]}],
                    },
                ),
                Capability(
                    intent=DISCUSS_PROCESS,
                    description="Answer a question about a stored BPMN model, or change it (as a new version).",
                    input_schema={
                        "type": "object",
                        "properties": {
                            "run_id": {"type": "string"},
                            "message": {"type": "string", "minLength": 1},
                            "version": {"type": "integer"},
                        },
                        "required": ["run_id", "message"],
                    },
                ),
            ],
        )

    def handle(self, request: AgentRequest) -> AgentResult:
        if request.intent == COMPARE_BPMN:
            return self._compare(request)
        if request.intent == DISCUSS_PROCESS:
            return self._discuss(request)
        if request.intent != ENGINEER_PROCESS:
            return AgentResult(
                agent="text_to_bpmn",
                intent=request.intent,
                status=JobStatus.failed,
                error=f"Unsupported intent {request.intent!r}; "
                      f"this agent serves {ENGINEER_PROCESS!r}, {COMPARE_BPMN!r} and {DISCUSS_PROCESS!r}.",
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
                run_ids = request.payload.get("run_ids", [])
                current = request.payload.get("current_artifact", "")
                try:
                    base = ArtifactStore(matching_run(runs_dir, run_ids, current, "bpmn.json", wrapped_json=True))
                except ValueError:  # the run may have been changed to another version since
                    base = find_version(run_ids, current, runs_dir)
                    if base is None:
                        raise
                evidence, process = pipe.revise(base, instructions)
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
            output["uncertainties"] = process.uncertainties
            # As in generation, diagnostics do not prevent saving compiled BPMN.
            output["status"] = "succeeded"
            store.save("revision_status", {"status": output["status"]})
        return AgentResult(
            agent="text_to_bpmn", intent=request.intent,
            status=JobStatus.succeeded, output=output, artifacts_ref=run_id,
        )

    def _compare(self, request: AgentRequest) -> AgentResult:
        """Compare two stored runs (``run_ids``) or two BPMN documents (``bpmn_a``, ``bpmn_b``)."""
        def fail(error: str) -> AgentResult:
            return AgentResult(agent="text_to_bpmn", intent=request.intent, status=JobStatus.failed, error=error)

        p = request.payload
        run_ids = p.get("run_ids")
        try:
            if run_ids is not None:
                if not isinstance(run_ids, list) or len(run_ids) != 2:
                    return fail("payload.run_ids must name the two runs to compare.")
                models = [load_model(run_id) for run_id in run_ids]
            else:
                models = [{"process_name": "", "bpmn_xml": p.get(key)} for key in ("bpmn_a", "bpmn_b")]
                if not all(isinstance(m["bpmn_xml"], str) and m["bpmn_xml"].strip() for m in models):
                    return fail("payload.run_ids, or payload.bpmn_a and payload.bpmn_b, are required.")
            a, b = models
            output = {"a": a, "b": b, "comparison": compare_bpmn(a["bpmn_xml"], b["bpmn_xml"])}
            if p.get("explain"):
                settings = self._settings or Settings.from_env()
                provider = self._provider or self._provider_factory(settings)
                output["explanation"] = explain_comparison(
                    provider, output["comparison"], name_a=a["process_name"], name_b=b["process_name"],
                    max_tokens=settings.max_tokens)
                output["provider"] = provider.name
        except (RunNotFoundError, InvalidBpmn, LLMError) as exc:
            return fail(str(exc))
        return AgentResult(agent="text_to_bpmn", intent=request.intent, status=JobStatus.succeeded, output=output)

    def _discuss(self, request: AgentRequest) -> AgentResult:
        """Answer or carry out ``message`` about the model of the stored run ``run_id``."""
        def fail(error: str) -> AgentResult:
            return AgentResult(agent="text_to_bpmn", intent=request.intent, status=JobStatus.failed, error=error)

        p = request.payload
        message = p.get("message")
        if not isinstance(message, str) or not message.strip():
            return fail("payload.message is required and must be non-empty.")
        try:
            settings = self._settings or Settings.from_env()
            provider = self._provider or self._provider_factory(settings)
            output = chat(provider, p.get("run_id"), message.strip(), version=p.get("version"), settings=settings)
        except (RunNotFoundError, VersionConflict, ChangeFailed, LLMError) as exc:
            return fail(str(exc))
        output |= {"run_id": p["run_id"], "provider": provider.name}
        return AgentResult(agent="text_to_bpmn", intent=request.intent, status=JobStatus.succeeded,
                           output=output, artifacts_ref=p["run_id"])
