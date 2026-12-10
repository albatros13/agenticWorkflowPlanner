"""Coordinator HTTP service — the single natural-language entry point for the user.

    uvicorn agents.coordinator.service:app --port 8000

Endpoints:
* ``POST /coordinator/message``          — main NL entry point
* ``GET  /coordinator/projects``         — list a user's projects
* ``GET  /coordinator/projects/{id}``    — project detail (state, runs, history)
* ``POST /coordinator/projects/{id}/compare`` — compare two of the project's models
* ``GET  /health``
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from agents.storage import is_safe_id
from agents.eflint_verifier.advice import ExplainRequest

from .coordinator import Coordinator, CoordinatorResponse
from .factory import build_coordinator
from .projects.store import ProjectNotFoundError
from .artifacts import RevisionConflict
from .workbench import WorkbenchAction, WorkbenchPatch, ArtifactKind, project_view
from agents.contract.base import AgentError
from agents.contract.service import output_of, serve

app = FastAPI(title="Coordinator agent")
# Built on first use, not at import: importing the module (tests, tooling) must not construct every
# agent and read every config. Tests may assign a ready-made coordinator here.
_coordinator: Coordinator | None = None

STATIC_DIR = Path(__file__).resolve().parent / "static"

# Single-user default until real auth is added.
DEFAULT_USER = os.getenv("DEFAULT_USER_ID", "default")


def _get() -> Coordinator:
    global _coordinator
    if _coordinator is None:
        _coordinator = build_coordinator()
    return _coordinator


def _user(user_id: str | None) -> str:
    """The caller's user id; 400 when it is not a safe single path component (e.g. ``..``)."""
    uid = user_id or DEFAULT_USER
    if not is_safe_id(uid):
        raise HTTPException(status_code=400, detail=f"invalid user id {uid!r}")
    return uid


class MessageRequest(BaseModel):
    text: str = Field(min_length=1)
    user_id: str | None = None
    project_id: str | None = None


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.post("/coordinator/message")
def message(req: MessageRequest) -> CoordinatorResponse:
    return _get().handle_message(_user(req.user_id), req.text, project_id=req.project_id)


@app.get("/coordinator/projects")
def list_projects(user_id: str | None = None) -> dict:
    refs = _get().store.list(_user(user_id))
    return {"projects": [r.model_dump() for r in refs]}


def _project(uid: str, project_id: str):
    try:
        return _get().store.get(uid, project_id)
    except ProjectNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/coordinator/projects/{project_id}")
def get_project(project_id: str, user_id: str | None = None) -> dict:
    project = _project(_user(user_id), project_id)
    return {**project_view(project), "artifacts": _get().project_artifacts(project)}


class ArtifactImportRequest(BaseModel):
    kind: Literal["eflint", "petri_net", "bpmn"]
    source: str = Field(min_length=1, max_length=2_000_000)
    expected_revision: str | None = None


@app.post("/coordinator/projects/{project_id}/artifacts")
def import_artifact(project_id: str, body: ArtifactImportRequest,
                    user_id: str | None = None) -> CoordinatorResponse:
    uid = _user(user_id)
    _project(uid, project_id)
    response = _get().import_artifact(uid, project_id, body.kind, body.source, body.expected_revision)
    if response.needs_input:
        raise HTTPException(status_code=400 if response.project else 404, detail=response.reply)
    return response


class CompareRequest(BaseModel):
    kind: Literal["bpmn", "petri_net", "petriflow"]
    refs: list[str] | None = Field(default=None, min_length=2, max_length=2,
                                   description="two of the project's runs; default: its last two of that kind")
    explain: bool = False


@app.post("/coordinator/projects/{project_id}/compare")
def compare_models(project_id: str, body: CompareRequest, user_id: str | None = None) -> CoordinatorResponse:
    intent = {"bpmn": "compare_bpmn", "petri_net": "compare_petri_nets", "petriflow": "compare_petriflow"}[body.kind]
    response = _get().compare(_project(_user(user_id), project_id), intent, refs=body.refs, explain=body.explain)
    if response.agent_result:
        output_of(response.agent_result)
    return response


class AdviceSelection(BaseModel):
    property_index: int = Field(default=0, ge=0)
    trace_index: int = Field(default=0, ge=0)


@app.post("/coordinator/projects/{project_id}/verification/{run_id}/advice")
def counterexample_advice(project_id: str, run_id: str, body: AdviceSelection,
                         user_id: str | None = None) -> dict:
    if not is_safe_id(run_id):
        raise HTTPException(status_code=404, detail="Counterexample not found.")
    try:
        selection = ExplainRequest(run_id=run_id, **body.model_dump())
        return _get().counterexample_advice(_user(user_id), project_id, selection)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Counterexample not found.") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid counterexample selection.") from exc


@app.delete("/coordinator/projects/{project_id}")
def delete_project(project_id: str, user_id: str | None = None) -> dict:
    _get().delete_project(_project(_user(user_id), project_id))
    return {"deleted": project_id}


class CreateProjectRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default='', max_length=2_000_000)


class PreviewRequest(BaseModel):
    source: str | None = Field(default=None, max_length=2_000_000)


@app.exception_handler(RevisionConflict)
async def revision_conflict(request, exc):
    return JSONResponse(status_code=409, content={'detail': str(exc), 'conflict': True})


@app.exception_handler(ProjectNotFoundError)
async def project_missing(request, exc):
    return JSONResponse(status_code=404, content={'detail': 'Project not found.'})


@app.exception_handler(AgentError)
async def agent_unavailable(request, exc):
    return JSONResponse(status_code=503, content={'detail': str(exc)})


@app.post('/coordinator/projects')
def create_project(body: CreateProjectRequest, user_id: str | None = None):
    if not body.name.strip():
        raise HTTPException(422, 'Enter a project name.')
    return _get()._new_project(_user(user_id), {'project_name': body.name.strip(),
        'process_description': body.description, 'force': True}, '')


@app.get('/coordinator/projects/{project_id}/workbench')
def get_workbench(project_id: str, user_id: str | None = None):
    try:
        return _get().workbench(_user(user_id), project_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.patch('/coordinator/projects/{project_id}/workbench')
def patch_workbench(project_id: str, body: WorkbenchPatch, user_id: str | None = None):
    try:
        return _get().patch_workbench(_user(user_id), project_id, body)
    except RevisionConflict:
        raise
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get('/coordinator/projects/{project_id}/artifacts/{kind}')
def read_artifact(project_id: str, kind: ArtifactKind, user_id: str | None = None):
    return _get().artifact(_project(_user(user_id), project_id), kind)


@app.post('/coordinator/projects/{project_id}/actions')
def action(project_id: str, body: WorkbenchAction, user_id: str | None = None):
    try:
        return _get().typed_action(_user(user_id), project_id, body)
    except RevisionConflict:
        raise
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post('/coordinator/projects/{project_id}/petri-net-preview')
def preview(project_id: str, body: PreviewRequest, user_id: str | None = None):
    try:
        return _get().petri_net_preview(_user(user_id), project_id, body.source)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get('/coordinator/projects/{project_id}/verification')
def verification_history(project_id: str, user_id: str | None = None):
    return _get().verification_runs(_user(user_id), project_id)


@app.get('/coordinator/projects/{project_id}/verification/{run_id}')
def verification_detail(project_id: str, run_id: str, user_id: str | None = None):
    _project(_user(user_id), project_id)
    try:
        return _get().verification_runs(_user(user_id), project_id, run_id)
    except KeyError as exc:
        raise HTTPException(404, 'Verification not found.') from exc


@app.get('/workbench')
def workbench_index() -> FileResponse:
    return FileResponse(STATIC_DIR / 'workbench' / 'index.html', headers={'Cache-Control': 'no-cache'})


@app.get("/")
def index() -> FileResponse:
    # no-cache: browsers revalidate (cheap 304) instead of showing a stale page after an update
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def main() -> None:  # pragma: no cover - manual entrypoint
    serve(app, int(os.getenv("COORDINATOR_PORT", "8000")), has_token=False)


if __name__ == "__main__":  # pragma: no cover
    main()
