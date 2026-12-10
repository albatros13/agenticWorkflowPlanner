"""Typed request/response models for the Petriflow generator (agent payload + ``POST /generate``)."""
from __future__ import annotations

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class InputType(str, Enum):
    bpmn_xml = "bpmn_xml"                # BPMN 2.0 XML
    text_to_bpmn_ir = "text_to_bpmn_ir"  # the text_to_bpmn agent's graph IR


class Severity(str, Enum):
    error = "error"
    warning = "warning"
    info = "info"


class Finding(BaseModel):
    severity: Severity
    code: str
    message: str
    element_ids: list[str] = Field(default_factory=list)


class GenerateRequest(BaseModel):
    input_type: InputType | None = None  # default: whichever input is given
    bpmn_xml: str | None = None
    text_to_bpmn_ir: dict[str, Any] | None = None
    model_name: str | None = None
    source_run_id: str | None = None  # the text_to_bpmn run that the input comes from

    @model_validator(mode="after")
    def _input_present(self) -> "GenerateRequest":
        if self.input_type is None:
            self.input_type = InputType.text_to_bpmn_ir if self.text_to_bpmn_ir and not self.bpmn_xml else InputType.bpmn_xml
        value = getattr(self, self.input_type.value)
        if not value or (isinstance(value, str) and not value.strip()):
            raise ValueError(f"a BPMN model is needed: input_type={self.input_type.value!r} requires a "
                             f"non-empty {self.input_type.value!r} field")
        return self


class ModelSummary(BaseModel):
    transitions: int
    automatic_transitions: int
    decisions: int
    places: int
    arcs: int
    roles: list[str]


class ValidationReport(BaseModel):
    # "passed" only when every reachable state was explored, see validation.check_soundness.
    soundness: Literal["passed", "failed", "not_checked"] = "not_checked"
    soundness_detail: str = ""
    findings: list[Finding] = Field(default_factory=list)


class GenerateResponse(BaseModel):
    """``succeeded``: there is a model. Whether it can run to its end is in ``validation``."""
    status: Literal["succeeded", "failed"]
    input_type: InputType
    process_name: str = ""
    model_summary: ModelSummary | None = None
    validation: ValidationReport | None = None
    warnings: list[Finding] = Field(default_factory=list)
    errors: list[Finding] = Field(default_factory=list)
    petriflow: str | None = None      # the model, as Petriflow XML
    petriflow_ref: str | None = None  # run_id under the agent's private storage
    # Where the model comes from: the text_to_bpmn run, if known, and a hash of its BPMN XML.
    source_run_id: str | None = None
    source_sha256: str | None = None
