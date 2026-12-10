"""Petriflow models that the user uploads: check one, and save it next to the generated ones."""
from __future__ import annotations

from pathlib import Path

from .config import Limits
from .generator import save, validate
from .model import InvalidPetriflow, Model, read_xml
from .schemas import ValidationReport


def check_petriflow(xml: str, limits: Limits) -> tuple[Model, ValidationReport]:
    """``InvalidPetriflow`` if it is not a Petriflow model that can be shown."""
    if len(xml.encode("utf-8")) > limits.max_input_bytes:
        raise InvalidPetriflow(f"The model is larger than {limits.max_input_bytes} bytes.")
    model = read_xml(xml)
    return model, validate(model, limits)


def store_petriflow(xml: str, runs_dir: Path, limits: Limits, *, name: str = "") -> str:
    """Check and save the model as it is; returns its reference."""
    model, validation = check_petriflow(xml, limits)
    return save({"status": "succeeded", "input_type": "petriflow", "process_name": name.strip() or model.title or "Uploaded model",
                 "model_summary": model.summary(), "validation": validation.model_dump(mode="json"), "warnings": []},
                xml, runs_dir)
