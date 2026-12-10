"""Orchestration: request -> BPMN -> Petriflow model -> checks -> saved run.

Kept free of transport concerns so it is testable without the HTTP service or the agent contract.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from pydantic import ValidationError

from agents.runs import new_run_id

from .compiler import BpmnConversionError, compile_bpmn
from .config import Limits
from .model import Model, schema_errors, to_xml
from .schemas import Finding, GenerateRequest, GenerateResponse, InputType, ModelSummary, Severity, ValidationReport
from .validation import check_soundness

MODEL_FILE = "model.xml"


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _failed(request: GenerateRequest, *errors: Finding) -> GenerateResponse:
    return GenerateResponse(status="failed", input_type=request.input_type, errors=list(errors))


def _error(code: str, message: str) -> Finding:
    return Finding(severity=Severity.error, code=code, message=message)


def validate(model: Model, limits: Limits) -> ValidationReport:
    verdict, detail, findings = check_soundness(model, max_states=limits.max_states, timeout_s=limits.soundness_timeout_s)
    return ValidationReport(soundness=verdict, soundness_detail=detail, findings=findings)


def save(response: GenerateResponse | dict, xml: str, runs_dir: Path) -> str:
    """Save a model and its response as a new run; returns the run id."""
    ref = new_run_id()
    data = response if isinstance(response, dict) else response.model_dump(mode="json", exclude={"petriflow"})
    run = runs_dir / ref
    run.mkdir(parents=True)
    (run / "response.json").write_text(json.dumps({**data, "petriflow_ref": ref}, indent=2), encoding="utf-8")
    # The model last: a folder is a saved model once it has one.
    (run / MODEL_FILE).write_text(xml, encoding="utf-8")
    return ref


def generate(request: GenerateRequest, *, limits: Limits, runs_dir: Path | None = None) -> GenerateResponse:
    raw = request.bpmn_xml if request.input_type is InputType.bpmn_xml else json.dumps(request.text_to_bpmn_ir)
    if len(raw.encode("utf-8")) > limits.max_input_bytes:
        return _failed(request, _error("input_too_large", f"Input exceeds the {limits.max_input_bytes}-byte limit."))
    try:
        if request.input_type is InputType.text_to_bpmn_ir:
            from agents.text_to_bpmn.pipeline.bpmn.compiler import BpmnCompiler  # noqa: PLC0415
            from agents.text_to_bpmn.pipeline.ir.models import Process  # noqa: PLC0415

            bpmn_xml = BpmnCompiler().compile(Process.model_validate(request.text_to_bpmn_ir)).bpmn_xml
        else:
            bpmn_xml = request.bpmn_xml
        model, warnings = compile_bpmn(bpmn_xml, name=request.model_name or "")
    except BpmnConversionError as exc:
        return _failed(request, *exc.findings)
    except ValidationError as exc:
        parts = [f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}" for e in exc.errors()[:5]]
        return _failed(request, _error("invalid_ir", "; ".join(parts)))

    xml = to_xml(model)
    if problems := schema_errors(xml):
        return _failed(request, _error("invalid_petriflow", "The generated model does not conform to the Petriflow schema: "
                                       + "; ".join(problems[:3])))
    response = GenerateResponse(
        status="succeeded", input_type=request.input_type, process_name=model.title,
        model_summary=ModelSummary(**model.summary()), validation=validate(model, limits), warnings=warnings,
        petriflow=xml, source_run_id=request.source_run_id,
        source_sha256=sha256(request.bpmn_xml) if request.input_type is InputType.bpmn_xml else None)
    if runs_dir is not None:
        response.petriflow_ref = save(response, xml, runs_dir)
    return response
