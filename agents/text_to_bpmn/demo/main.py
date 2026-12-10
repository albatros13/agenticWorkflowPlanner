"""Demo API: natural-language process text -> extracted resources + BPMN diagram.

POST /api/generate runs the pipeline (ingest -> evidence -> IR -> terminology ->
BPMN/DMN) on submitted text and returns the BPMN XML plus the extracted resources
for display. The static frontend at ``/`` renders the diagram with bpmn-js.

POST /api/extract_text?name=... turns an uploaded file (the raw request body: .txt, .md, .pdf, .doc or
.docx) into text, which the page shows for review before generating.

POST /api/precheck asks the LLM whether a text describes a process at all (optional, before generating).
GET /api/settings returns the output token limit and its allowed range.

GET /api/runs lists the runs saved in the agent's storage, and GET /api/runs/{run_id} returns a
stored run in the same shape as /api/generate (see ``agents/text_to_bpmn/runs.py``), so existing
diagrams can be viewed without generating again. DELETE /api/runs/{run_id} deletes one.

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
from agents.text_to_bpmn.agent import ENGINEER_PROCESS, TextToBpmnHandler
from agents.text_to_bpmn.runs import RunNotFoundError, delete_run, list_runs, load_run, runs_dir
from agents.text_to_bpmn.pipeline.config import MAX_MAX_TOKENS, MIN_MAX_TOKENS, Settings
from agents.text_to_bpmn.pipeline.ingestion.text_extract import UnreadableDocument, extract_text
from agents.text_to_bpmn.pipeline.llm.base import LLMError, LLMProvider
from agents.text_to_bpmn.pipeline.precheck import assess_process, check_text
from agents.text_to_bpmn.shaping import select_provider

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(title="Guideline-to-BPMN demo")


class GenerateRequest(BaseModel):
    text: str = Field(min_length=1)
    process_name: str = ""
    # The most one model answer may contain; None: the configured default.
    max_tokens: int | None = Field(default=None, ge=MIN_MAX_TOKENS, le=MAX_MAX_TOKENS)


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
            payload={"text": req.text, "process_name": req.process_name},
        )
    )
    if not result.ok:  # surface pipeline/LLM failures to the UI
        raise HTTPException(status_code=422, detail=result.error)
    return result.output


# Uploads are read into memory; refuse anything larger.
MAX_UPLOAD_BYTES = int(os.getenv("TEXT_TO_BPMN_MAX_UPLOAD_BYTES", str(25 * 1024 * 1024)))


@app.post("/api/extract_text")
async def extract_uploaded_text(name: str, request: Request, max_tokens: int | None = None) -> dict:
    """The text of the uploaded file, and whether it can be processed within ``max_tokens``."""
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail=f"The file is larger than {MAX_UPLOAD_BYTES // 2**20} MB.")
    try:
        text = await run_in_threadpool(extract_text, name, bytes(data))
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
        return load_run(run_id)
    except RunNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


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


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/")
def index() -> FileResponse:
    # no-cache: browsers revalidate (cheap 304) instead of showing a stale page after an update
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


mount_demo_ui(app)
app.mount("/", StaticFiles(directory=str(STATIC_DIR)), name="static")
