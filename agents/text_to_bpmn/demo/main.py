"""Demo API: natural-language process text -> extracted resources + BPMN diagram.

POST /api/generate runs the pipeline (ingest -> evidence -> IR ->
BPMN/DMN) on submitted text and returns the BPMN XML plus the extracted resources
for display. With ``map_terms``, the terms in the text are also mapped to a standard ontology. The static frontend at ``/`` renders the diagram with bpmn-js.

POST /api/extract_text?name=... turns an uploaded file (the raw request body: .txt, .md, .pdf, .doc or
.docx) into text, which the page shows for review before generating.

POST /api/check_bpmn?name=... checks an uploaded BPMN file and POST /api/runs stores it.

POST /api/precheck asks the LLM whether a text describes a process at all (optional, before generating).
GET /api/settings returns the output token limit and its allowed range.

GET /api/runs lists the runs saved in the agent's storage, and GET /api/runs/{run_id} returns a
stored run in the same shape as /api/generate (see ``agents/text_to_bpmn/runs.py``), so existing
diagrams can be viewed without generating again. DELETE /api/runs/{run_id} deletes one.

GET /api/compare?a=...&b=... compares the models of two stored runs, and POST /api/compare/explain has
the LLM explain the differences.

POST /api/runs/{run_id}/chat asks the LLM about a stored model or has it change the model, which makes
a new version; /version goes to a version (undo, redo) and /clone copies one to a new run.

This endpoint is now a thin back-compat shim over the ``text_to_bpmn`` agent
(``agents/text_to_bpmn``): it selects the provider and delegates to
:class:`~agents.text_to_bpmn.agent.TextToBpmnHandler`, which runs the unchanged pipeline.
New clients should talk to the coordinator instead (see ``docs/planning-instructions/coordinator/IMPLEMENTATION_PLAN.md``).
"""
from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from demo_ui import mount_demo_ui

from agents.contract import AgentRequest
from agents.text_to_bpmn.agent import COMPARE_BPMN, DISCUSS_PROCESS, ENGINEER_PROCESS, TextToBpmnHandler
from agents.text_to_bpmn.runs import RunNotFoundError, delete_run, list_runs, load_model, load_run, runs_dir
from agents.text_to_bpmn.pipeline.config import MAX_MAX_TOKENS, MIN_MAX_TOKENS, Settings
from agents.text_to_bpmn.pipeline.ingestion.text_extract import UnreadableDocument, extract_text
from agents.text_to_bpmn.pipeline.llm.base import LLMError, LLMProvider
from agents.text_to_bpmn.pipeline.precheck import assess_process, check_text
from agents.text_to_bpmn.uploads import check_bpmn, store_bpmn
from agents.text_to_bpmn.versions import VersionConflict, chat_log, clone, go_to, history
from agents.text_to_bpmn.shaping import select_provider

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="Guideline-to-BPMN demo")


class GenerateRequest(BaseModel):
    text: str = Field(min_length=1)
    process_name: str = ""
    map_terms: bool = False  # also map the terms in the text to a standard ontology
    # The most one model answer may contain; None: the configured default.
    max_tokens: int | None = Field(default=None, ge=MIN_MAX_TOKENS, le=MAX_MAX_TOKENS)


class CompareRequest(BaseModel):
    a: str = Field(min_length=1)
    b: str = Field(min_length=1)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1)
    version: int  # the version of the model that the user is looking at
    max_tokens: int | None = Field(default=None, ge=MIN_MAX_TOKENS, le=MAX_MAX_TOKENS)


class VersionRequest(BaseModel):
    version: int
    base: int  # the version of the model that the user is looking at


class CloneRequest(BaseModel):
    version: int
    name: str = ""


class StoreRequest(BaseModel):
    bpmn_xml: str = Field(min_length=1)
    name: str = ""
    filename: str = ""


class PrecheckRequest(BaseModel):
    text: str = Field(min_length=1)


def _select_provider(settings: Settings) -> LLMProvider:
    """Pick a real provider for the demo (overridable in tests via monkeypatch)."""
    return select_provider(settings)


def _provider_or_503(settings: Settings) -> LLMProvider:
    try:
        return _select_provider(settings)
    except LLMError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


def _require_usable(text: str, max_tokens: int) -> None:
    errors = check_text(text, max_tokens).errors
    if errors:
        raise HTTPException(status_code=422, detail=" ".join(errors))


@app.get("/api/settings")
def get_settings() -> dict:
    return {"max_tokens": Settings.from_env().max_tokens, "min": MIN_MAX_TOKENS, "max": MAX_MAX_TOKENS}


@app.post("/api/precheck")
def precheck(req: PrecheckRequest) -> dict:
    """The LLM's verdict on whether the text describes a process: ``{is_process, reason}``."""
    settings = Settings.from_env()
    _require_usable(req.text, settings.max_tokens)
    try:
        return assess_process(_provider_or_503(settings), req.text)
    except LLMError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/generate")
def generate(req: GenerateRequest) -> dict:
    settings = Settings.from_env()
    if req.max_tokens is not None:
        settings = replace(settings, max_tokens=req.max_tokens)
    _require_usable(req.text, settings.max_tokens)
    provider = _provider_or_503(settings)

    handler = TextToBpmnHandler(provider=provider, settings=settings)
    result = handler.handle(
        AgentRequest(
            intent=ENGINEER_PROCESS,
            payload={"text": req.text, "process_name": req.process_name, "map_terms": req.map_terms},
        )
    )
    if not result.ok:  # surface pipeline/LLM failures to the UI
        raise HTTPException(status_code=422, detail=result.error)
    return result.output | {
        "process_name": load_model(result.output["run_id"])["process_name"],
        "history": history(result.output["run_id"]), "chat": []}


# Uploads are read into memory; refuse anything larger.
MAX_UPLOAD_BYTES = int(os.getenv("TEXT_TO_BPMN_MAX_UPLOAD_BYTES", str(25 * 1024 * 1024)))


async def _upload(request: Request) -> bytes:
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail=f"The file is larger than {MAX_UPLOAD_BYTES // 2**20} MB.")
    return bytes(data)


@app.post("/api/check_bpmn")
async def check_uploaded_bpmn(name: str, request: Request) -> dict:
    """Check the uploaded BPMN file. It can be stored if there are no ``errors``."""
    checked = await run_in_threadpool(check_bpmn, await _upload(request), name)
    return {"process_name": checked.name, "bpmn_xml": checked.xml, "errors": checked.errors,
            "warnings": checked.warnings, "validation": checked.validation, "resources": checked.resources}


@app.post("/api/runs")
def store_run(req: StoreRequest) -> dict:
    """Store an uploaded BPMN model: ``{run_id}``."""
    checked = check_bpmn(req.bpmn_xml.encode("utf-8"), req.filename)
    if checked.errors:
        raise HTTPException(status_code=422, detail=" ".join(checked.errors))
    return {"run_id": store_bpmn(checked, name=req.name, filename=req.filename)}


@app.post("/api/extract_text")
async def extract_uploaded_text(name: str, request: Request, max_tokens: int | None = None) -> dict:
    """The text of the uploaded file, and whether it can be processed within ``max_tokens``."""
    data = await _upload(request)
    try:
        text = await run_in_threadpool(extract_text, name, data)
    except UnreadableDocument as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    check = check_text(text, max_tokens or Settings.from_env().max_tokens)
    return {"name": name, "text": text, "check": check.to_dict()}


@app.get("/api/runs")
def runs() -> dict:
    """Stored runs that have a BPMN model, newest first."""
    return {"runs_dir": str(runs_dir()), "runs": list_runs()}


@app.get("/api/runs/{run_id}")
def run(run_id: str) -> dict:
    """A stored run, in the same shape as /api/generate (plus source_text, saved_at, warnings)."""
    try:
        return load_run(run_id) | {"history": history(run_id), "chat": chat_log(run_id)}
    except RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


_CHANGED = "The model was changed in the meantime, probably in another window. Open it again and retry."


@app.post("/api/runs/{run_id}/chat")
def chat(run_id: str, req: ChatRequest) -> dict:
    """Ask about the run's model or have it changed: ``{action, reply, version, run}``."""
    try:
        if history(run_id)["current"] != req.version:
            raise HTTPException(status_code=409, detail=_CHANGED)
    except RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    settings = Settings.from_env()
    if req.max_tokens is not None:
        settings = replace(settings, max_tokens=req.max_tokens)
    result = TextToBpmnHandler(provider=_provider_or_503(settings), settings=settings).handle(AgentRequest(
        intent=DISCUSS_PROCESS, payload={"run_id": run_id, "message": req.message, "version": req.version}))
    if not result.ok:
        raise HTTPException(status_code=422, detail=result.error)
    return result.output | {"run": run(run_id)}


@app.post("/api/runs/{run_id}/version")
def change_version(run_id: str, req: VersionRequest) -> dict:
    """Go to a version of the run's model (undo, redo); returns the run."""
    try:
        go_to(run_id, req.version, base=req.base)
    except RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except VersionConflict as exc:
        raise HTTPException(status_code=409, detail=_CHANGED) from exc
    return run(run_id)


@app.post("/api/runs/{run_id}/clone")
def clone_version(run_id: str, req: CloneRequest) -> dict:
    """Copy a version of the run's model to a new run: ``{run_id}``."""
    try:
        return {"run_id": clone(run_id, req.version, name=req.name)}
    except RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except VersionConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.delete("/api/runs/{run_id}")
def remove_run(run_id: str) -> dict:
    """Delete a stored run: its whole folder."""
    try:
        delete_run(run_id)
    except RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"could not delete run {run_id!r}: {exc.strerror or exc}") from exc
    return {"deleted": run_id}


def _compare(a: str, b: str, provider: LLMProvider | None = None, settings: Settings | None = None) -> dict:
    result = TextToBpmnHandler(provider=provider, settings=settings).handle(
        AgentRequest(intent=COMPARE_BPMN, payload={"run_ids": [a, b], "explain": provider is not None}))
    if not result.ok:
        raise HTTPException(status_code=422, detail=result.error)
    return result.output


@app.get("/api/compare")
def compare(a: str, b: str) -> dict:
    """The models of two stored runs (``a``, ``b``) and their ``comparison``. No LLM is involved."""
    return _compare(a, b)


@app.post("/api/compare/explain")
def explain(req: CompareRequest) -> dict:
    """The differences between two stored runs in the LLM's words: ``{explanation, provider}``."""
    settings = Settings.from_env()
    output = _compare(req.a, req.b, _provider_or_503(settings), settings)
    return {"explanation": output["explanation"], "provider": output["provider"]}


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/")
def index() -> FileResponse:
    # no-cache: browsers revalidate (cheap 304) instead of showing a stale page after an update
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


mount_demo_ui(app)
app.mount("/", StaticFiles(directory=str(STATIC_DIR)), name="static")
