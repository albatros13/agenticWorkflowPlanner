"""Petriflow demo: generate, browse, upload, play and compare Petriflow models in the browser.

    uv run uvicorn agents.petriflow_generator.demo.main:app --port 8230     # open http://localhost:8230

* makes a Petriflow model from a saved ``text_to_bpmn`` run (same path as ``from_bpmn_run``);
* lists the saved models (``storage/runs/<ref>/model.xml``; ``PETRIFLOW_RUNS_DIR`` overrides), deletes
  them on request, and accepts uploaded or pasted Petriflow XML, which can be saved too;
* draws and plays a model in the browser, with Netgrif's own libraries (loaded from a CDN);
* compares two saved models.

Nothing is sent to Netgrif: to run a model there, download it and open it in their Builder.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from demo_ui import mount_demo_ui

from agents.contract.operations import NotFound
from agents.petri_net_generator.from_bpmn_run import default_runs_dir, list_runs
from agents.text_to_bpmn.pipeline.config import Settings
from agents.text_to_bpmn.pipeline.llm.base import LLMError
from agents.text_to_bpmn.shaping import default_provider

from ..agent import PetriflowGeneratorHandler
from ..compare import compare_petriflow, explain_models
from ..from_bpmn_run import convert_run
from ..model import InvalidPetriflow, read_xml
from ..store import list_models, model_path, read_model
from ..uploads import check_petriflow, store_petriflow

STATIC_DIR = Path(__file__).resolve().parent / "static"
_REF = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

app = FastAPI(title="Petriflow generator")
_handler = PetriflowGeneratorHandler()  # resolves the runs folder (PETRIFLOW_RUNS_DIR / agent storage)


class XmlRequest(BaseModel):
    xml: str = Field(min_length=1)


class StoreRequest(XmlRequest):
    name: str = Field(default="", max_length=200)


class ConvertRequest(BaseModel):
    run_id: str = Field(pattern=_REF.pattern)
    source: Literal["bpmn", "ir"] = "bpmn"


class CompareRequest(BaseModel):
    a: str = Field(min_length=1)
    b: str = Field(min_length=1)


def _model_path(ref: str) -> Path:
    try:
        return model_path(_handler.runs(), ref)
    except NotFound as exc:
        raise HTTPException(404, str(exc)) from exc


def _load(ref: str):
    """A saved model: its XML, the model and the response that was saved with it."""
    _model_path(ref)
    xml, response = read_model(_handler.runs(), ref)
    try:
        return xml, read_xml(xml), response
    except InvalidPetriflow as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/models")
def models() -> dict:
    """The saved models, newest first."""
    return {"runs_dir": str(_handler.runs()), "models": list_models(_handler.runs())}


@app.post("/api/models")
def store_model(req: StoreRequest) -> dict:
    try:
        return {"ref": store_petriflow(req.xml, _handler.runs(), _handler.limits(), name=req.name)}
    except InvalidPetriflow as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/check")
def check(req: XmlRequest) -> dict:
    """An uploaded model, as ``GET /api/models/{ref}`` has it."""
    try:
        model, validation = check_petriflow(req.xml, _handler.limits())
    except InvalidPetriflow as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"ref": None, "name": model.title, "xml": req.xml, "model": model.describe(),
            "validation": validation.model_dump(mode="json"), "warnings": []}


@app.get("/api/models/{ref}")
def model(ref: str) -> dict:
    xml, parsed, response = _load(ref)
    return {"ref": ref, "name": response.get("process_name") or parsed.title, "xml": xml, "model": parsed.describe(),
            "validation": response.get("validation"), "warnings": response.get("warnings") or []}


@app.get("/api/models/{ref}/xml")
def model_xml(ref: str) -> PlainTextResponse:
    return PlainTextResponse(_model_path(ref).read_text(encoding="utf-8"), media_type="application/xml",
                             headers={"Content-Disposition": f'attachment; filename="{ref}.petriflow.xml"'})


@app.delete("/api/models/{ref}")
def delete_model(ref: str) -> dict:
    run = _model_path(ref).parent
    try:
        shutil.rmtree(run)
    except OSError as exc:
        raise HTTPException(500, f"could not delete model {ref!r}: {exc.strerror or exc}") from exc
    return {"deleted": ref}


@app.get("/api/bpmn_runs")
def bpmn_runs() -> dict:
    """text_to_bpmn runs that have a BPMN model and can be converted."""
    return {"runs": list(reversed(list_runs(default_runs_dir())))}


@app.post("/api/convert")
def convert(req: ConvertRequest) -> dict:
    run = default_runs_dir() / req.run_id
    if not run.is_dir():
        raise HTTPException(404, f"no text_to_bpmn run {req.run_id!r}")
    try:
        result = convert_run(run, source=req.source, handler=_handler)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    out = result.get("output") or {}
    if out.get("status") != "succeeded":
        raise HTTPException(422, "\n".join(e["message"] for e in out.get("errors", [])) or result.get("error") or "conversion failed")
    return {"ref": out["petriflow_ref"]}


@app.get("/api/compare")
def compare(a: str, b: str) -> dict:
    """Two saved models (``a``, ``b``: name and XML) and their ``comparison``."""
    sides = {"a": (a, *_load(a)), "b": (b, *_load(b))}
    out = {side: {"ref": ref, "name": response.get("process_name") or m.title, "xml": xml, "model": m.describe()}
           for side, (ref, xml, m, response) in sides.items()}
    return {**out, "comparison": compare_petriflow(sides["a"][2], sides["b"][2])}


@app.post("/api/compare/explain")
def explain(req: CompareRequest) -> dict:
    """The differences between two saved models in the LLM's words: ``{explanation, provider}``."""
    (_, a, response_a), (_, b, response_b) = _load(req.a), _load(req.b)
    try:
        provider = _select_provider()
    except LLMError as exc:
        raise HTTPException(503, str(exc)) from exc
    try:
        explanation = explain_models(provider, a, b, name_a=response_a.get("process_name") or a.title,
                                     name_b=response_b.get("process_name") or b.title,
                                     max_tokens=Settings.from_env().max_tokens)
    except LLMError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"explanation": explanation, "provider": provider.name}


def _select_provider():
    """The LLM that explains differences (overridable in tests via monkeypatch)."""
    return default_provider()


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


mount_demo_ui(app)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
