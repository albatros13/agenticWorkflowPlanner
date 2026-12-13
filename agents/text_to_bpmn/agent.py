"""The text->BPMN agent handler: generates BPMN models (``engineer_process``), compares two of them
(``compare_bpmn``), and answers questions about or changes one (``discuss_process``).

Generation runs the staged pipeline (ingest_text -> evidence -> interpret -> compile_bpmn; optionally
the terms in the text are mapped to an ontology),
then packages the result into an :class:`AgentResult`.
"""
from __future__ import annotations

from typing import Callable

from agents.contract import AgentHandler, AgentManifest, AgentRequest, AgentResult, Capability
from agents.contract.models import JobStatus
from agents.contract.operations import REF_SCHEMA, error_code, run_operation, text_field
from agents.runs import matching_run, new_run_id

from .chat import ChangeFailed, chat
from .compare import InvalidBpmn, compare_bpmn, explain_comparison
from .pipeline.config import Settings
from .pipeline.llm.base import LLMError, LLMProvider
from .pipeline.pipeline.artifacts import ArtifactStore
from .pipeline.pipeline.runner import Pipeline
from .runs import RunNotFoundError, delete_run, list_runs, load_model, load_run, runs_dir as default_runs_dir
from .uploads import check_bpmn, store_bpmn
from .versions import VersionConflict, chat_log, clone, find_version, go_to, history
from .terms import ARTIFACT as TERM_MAPPINGS, configured_mapper, map_terms
from .shaping import build_resources, build_validation, select_provider

ENGINEER_PROCESS = "engineer_process"
COMPARE_BPMN = "compare_bpmn"
DISCUSS_PROCESS = "discuss_process"
LIST_BPMN = "list_bpmn"
GET_BPMN = "get_bpmn"
STORE_BPMN = "store_bpmn"
SET_BPMN_VERSION = "set_bpmn_version"
CLONE_BPMN = "clone_bpmn"
DELETE_BPMN = "delete_bpmn"  # not advertised, so that chat cannot reach it

_VERSION_SCHEMA = {
    "type": "object",
    "properties": {"ref": {"type": "string"}, "version": {"type": "integer"},
                   "base": {"type": "integer", "description": "refuse unless this is the current version"}},
    "required": ["ref", "version"],
}
_CLONE_SCHEMA = {
    "type": "object",
    "properties": {"ref": {"type": "string"}, "name": {"type": "string"},
                   "version": {"type": "integer", "description": "default: the current one"}},
    "required": ["ref"],
}


class TextToBpmnHandler(AgentHandler):
    """Wraps :class:`.pipeline.pipeline.runner.Pipeline` behind the agent contract.

    The agent is configured with its **LLM calling interface**, in priority order:

    * ``provider`` — a concrete :class:`LLMProvider` instance (tests inject
      :class:`ScriptedLLMProvider`; a coordinator may pass an already-resolved one).
    * ``provider_factory`` — a callable ``(Settings) -> LLMProvider`` used to build a
      provider per request. Defaults to :func:`select_provider`, which resolves a real
      api-backed provider (Anthropic/OpenAI) from configuration.

    ``term_mapper`` is the ontology mapping agent, for requests with ``map_terms``: what
    :func:`~agents.contract.base.call_agent` takes. Defaults to the one in ``config/agents.json``.

    This keeps model/provider selection out of the pipeline and fully injectable.
    """

    def __init__(
        self,
        *,
        provider: LLMProvider | None = None,
        provider_factory: Callable[[Settings], LLMProvider] | None = None,
        settings: Settings | None = None,
        term_mapper=None,
    ):
        self._provider = provider
        self._provider_factory = provider_factory or select_provider
        self._settings = settings
        self.term_mapper = term_mapper or configured_mapper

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
                            "map_terms": {"type": "boolean", "default": False,
                                          "description": "also map the terms in the text to a standard ontology"},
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
                Capability(intent=LIST_BPMN, description="List the stored models."),
                Capability(intent=GET_BPMN, input_schema=REF_SCHEMA,
                           description="Read a stored model, with its versions and the conversation about it."),
                Capability(intent=STORE_BPMN, description="Store a BPMN model as it is.", input_schema={
                    "type": "object", "properties": {"source": {"type": "string"}, "name": {"type": "string"}},
                    "required": ["source"]}),
                Capability(intent=SET_BPMN_VERSION, input_schema=_VERSION_SCHEMA,
                           description="Go to another version of a stored model (undo, redo)."),
                Capability(intent=CLONE_BPMN, input_schema=_CLONE_SCHEMA,
                           description="Copy a version of a stored model to a model of its own."),
            ],
        )

    def handle(self, request: AgentRequest) -> AgentResult:
        if request.intent == COMPARE_BPMN:
            return self._compare(request)
        if request.intent == DISCUSS_PROCESS:
            return self._discuss(request)
        operation = {LIST_BPMN: self._list, GET_BPMN: self._get, STORE_BPMN: self._store, CLONE_BPMN: self._clone,
                     SET_BPMN_VERSION: self._set_version, DELETE_BPMN: self._delete}.get(request.intent)
        if operation:
            return run_operation("text_to_bpmn", request, operation)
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
        wants_terms = request.payload.get("map_terms", False)
        if not isinstance(wants_terms, bool):
            return AgentResult(
                agent="text_to_bpmn", intent=request.intent, status=JobStatus.failed,
                error="payload.map_terms must be true or false.", error_code="invalid",
            )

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

        base = None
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
            model = pipe.compile_bpmn()
        except Exception as exc:  # surface pipeline/LLM failures
            return AgentResult(
                agent="text_to_bpmn", intent=request.intent, status=JobStatus.failed,
                artifacts_ref=run_id, error=f"{type(exc).__name__}: {exc}",
            )

        # The terms are those of the source text, which a change of the model leaves as it is.
        term_mappings, term_error = (base.load(TERM_MAPPINGS) if base else None), None
        if wants_terms:
            found, term_error = map_terms(self.term_mapper, store.require("document")["text"],
                                          correlation_id=request.correlation_id)
            if term_error is None:
                term_mappings = found
        if term_mappings is not None:
            store.save(TERM_MAPPINGS, term_mappings)

        output = {
            "run_id": run_id,
            "provider": provider.name,
            "bpmn_xml": model.bpmn_xml,
            "dmn_xml": model.dmn_xml,
            "resources": build_resources(evidence, process, model, term_mappings),
            "validation": build_validation(model.bpmn_xml, model.dmn_xml),
            "model_warnings": process.warnings,
        }
        if term_error:
            output["term_mapping_error"] = term_error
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
        """Compare two stored runs (``run_ids``) or two BPMN documents (``bpmn_a``, ``bpmn_b``). As with the
        other agents, they may also be called ``refs``, ``a`` and ``b``."""
        def fail(error: str, code: str | None = "invalid") -> AgentResult:
            return AgentResult(agent="text_to_bpmn", intent=request.intent, status=JobStatus.failed, error=error,
                               error_code=code)

        names = {"refs": "run_ids", "a": "bpmn_a", "b": "bpmn_b"}
        p = {names.get(key, key): value for key, value in request.payload.items()}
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
            return fail(str(exc), "unavailable" if isinstance(exc, LLMError) else error_code(exc))
        return AgentResult(agent="text_to_bpmn", intent=request.intent, status=JobStatus.succeeded, output=output)

    def _discuss(self, request: AgentRequest) -> AgentResult:
        """Answer or carry out ``message`` about the model of the stored run ``run_id``. If that changed
        the model, the output has the new one too."""
        def fail(error: str, code: str | None = "invalid") -> AgentResult:
            return AgentResult(agent="text_to_bpmn", intent=request.intent, status=JobStatus.failed, error=error,
                               error_code=code)

        p = request.payload
        message = p.get("message")
        if not isinstance(message, str) or not message.strip():
            return fail("payload.message is required and must be non-empty.")
        try:
            settings = self._settings or Settings.from_env()
            provider = self._provider or self._provider_factory(settings)
            output = chat(provider, p.get("run_id"), message.strip(), version=p.get("version"), settings=settings)
            if output["version"] is not None:
                output["bpmn_xml"] = load_model(p["run_id"])["bpmn_xml"]
        except (RunNotFoundError, VersionConflict, ChangeFailed, LLMError) as exc:
            return fail(str(exc), "unavailable" if isinstance(exc, LLMError) else error_code(exc))
        output |= {"run_id": p["run_id"], "provider": provider.name}
        return AgentResult(agent="text_to_bpmn", intent=request.intent, status=JobStatus.succeeded,
                           output=output, artifacts_ref=p["run_id"])

    # --- stored models --------------------------------------------------------------------------
    def _list(self, payload: dict) -> dict:
        return {"models": [{"ref": run["run_id"], "name": run["process_name"], **run} for run in list_runs()]}

    def _get(self, payload: dict) -> dict:
        ref = text_field(payload, "ref")
        run = load_run(ref)
        return {"ref": ref, "name": run["process_name"], "source": run["bpmn_xml"], **run,
                "history": history(ref), "chat": chat_log(ref)}

    def _store(self, payload: dict) -> dict:
        checked = check_bpmn(text_field(payload, "source").encode("utf-8"))
        ref = store_bpmn(checked, name=text_field(payload, "name", required=False))  # ValueError if it has errors
        return {"ref": ref, "warnings": checked.warnings}

    def _set_version(self, payload: dict) -> dict:
        ref, version = text_field(payload, "ref"), _version(payload)
        if version is None:
            raise ValueError("payload.version is required.")
        go_to(ref, version, base=_version(payload, "base"))
        return self._get(payload)

    def _clone(self, payload: dict) -> dict:
        ref, version = text_field(payload, "ref"), _version(payload)
        return {"ref": clone(ref, history(ref)["current"] if version is None else version,
                             name=text_field(payload, "name", required=False))}

    def _delete(self, payload: dict) -> dict:
        ref = text_field(payload, "ref")
        delete_run(ref)
        return {"deleted": ref}


def _version(payload: dict, name: str = "version") -> int | None:
    value = payload.get(name)
    if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
        raise ValueError(f"payload.{name} must be a whole number.")
    return value
