"""The REST contract every agent service exposes, built once.

``make_agent_app`` returns a FastAPI app with the shared endpoints

* ``GET  /health``
* ``GET  /agent/manifest``
* ``POST /agent/invoke_sync`` — blocking invocation
* ``POST /agent/invoke``      — starts the work in the background; returns a :class:`Job` to poll
* ``GET  /agent/jobs/{id}``

so each agent's ``service.py`` only adds its own typed convenience endpoints, such as those of
``add_model_routes``. ``get_handler`` is called per request, so a test can replace the module's
handler after the app is built.

With ``AGENT_API_TOKEN`` in the environment (not in ``.env``), everything but ``/health`` needs the
header ``Authorization: Bearer <token>``.
"""
from __future__ import annotations

import hmac
import ipaddress
import logging
import os
import uuid
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from typing import Callable

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .base import AgentHandler
from .models import AgentRequest, AgentResult, Job, JobStatus

log = logging.getLogger(__name__)

MAX_JOBS = 1000  # finished jobs kept for polling; the oldest are dropped beyond this
MAX_UNFINISHED = 100  # more are refused
WORKERS = 4
_DONE = (JobStatus.succeeded, JobStatus.failed)
_HTTP_STATUS = {"not_found": 404, "conflict": 409, "unavailable": 503}


class JobTable:
    """Bounded in-memory job table (artifacts persist in the agent's runs folder)."""

    def __init__(self, max_jobs: int = MAX_JOBS):
        self._jobs: OrderedDict[str, Job] = OrderedDict()
        self._max = max_jobs
        self._lock = Lock()

    def add(self, job: Job) -> Job:
        with self._lock:
            self._jobs[job.job_id] = job
            finished = [i for i, j in self._jobs.items() if j.status in _DONE]
            for job_id in finished[:max(0, len(self._jobs) - self._max)]:
                del self._jobs[job_id]
        return job

    def get(self, job_id: str) -> Job:
        with self._lock:
            return self._jobs.get(job_id) or Job(job_id=job_id, status=JobStatus.failed, error="unknown job")

    def unfinished(self) -> int:
        with self._lock:
            return sum(j.status not in _DONE for j in self._jobs.values())

    def __len__(self) -> int:
        return len(self._jobs)


def make_agent_app(title: str, get_handler: Callable[[], AgentHandler], *,
                   max_jobs: int = MAX_JOBS) -> FastAPI:
    app = FastAPI(title=title)
    jobs = JobTable(max_jobs)
    app.state.jobs = jobs
    pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="agent-job")  # starts threads when used
    submitting = Lock()

    @app.middleware("http")
    async def check_token(request, call_next):
        token = os.getenv("AGENT_API_TOKEN")
        if token and request.url.path != "/health":
            given = request.headers.get("authorization", "")
            if not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
                return JSONResponse(status_code=401, content={"detail": "A valid API token is required."},
                                    headers={"WWW-Authenticate": "Bearer"})
        return await call_next(request)

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/agent/manifest")
    def manifest() -> dict:
        return get_handler().manifest().model_dump() | {"supports_async": True}

    @app.post("/agent/invoke_sync")
    def invoke_sync(request: AgentRequest) -> AgentResult:
        """Blocking invocation — convenient for fast/local callers and tests."""
        return get_handler().handle(request)

    def work(job_id: str, request: AgentRequest) -> None:
        jobs.add(Job(job_id=job_id, status=JobStatus.running))
        try:
            result = get_handler().handle(request)
            done = Job(job_id=job_id, status=JobStatus.succeeded if result.ok else JobStatus.failed,
                       result=result, error=result.error)
        except Exception:
            log.exception("job %s (%s) failed", job_id, request.intent)
            done = Job(job_id=job_id, status=JobStatus.failed, error="Internal error.")
        jobs.add(done)

    @app.post("/agent/invoke")
    def invoke(request: AgentRequest) -> Job:
        """Starts the work in the background: poll ``/agent/jobs/{job_id}`` until it succeeded or failed.
        Jobs are kept in memory, so they do not survive a restart."""
        with submitting:
            if jobs.unfinished() >= MAX_UNFINISHED:
                raise HTTPException(503, "Too many jobs are waiting; try again later.", headers={"Retry-After": "30"})
            job = jobs.add(Job(job_id=uuid.uuid4().hex[:12]))
        pool.submit(work, job.job_id, request)
        return job

    @app.get("/agent/jobs/{job_id}")
    def job_status(job_id: str) -> Job:
        return jobs.get(job_id)

    return app


# --- typed endpoints ---------------------------------------------------------------------------
def output_of(result: AgentResult) -> dict:
    """The output of a result; a failed one becomes an HTTP error."""
    if not result.ok:
        raise HTTPException(_HTTP_STATUS.get(result.error_code, 422), result.error)
    return result.output


class NewModel(BaseModel):
    source: str = Field(min_length=1, description="the model: BPMN, PNML or Petriflow XML")
    name: str = Field(default="", max_length=200)


class Comparison(BaseModel):
    refs: list[str] | None = Field(default=None, min_length=2, max_length=2, description="two stored models")
    a: str | None = Field(default=None, description="or: a model")
    b: str | None = Field(default=None, description="and another")
    explain: bool = Field(default=False, description="also have the LLM explain the differences")


def add_model_routes(app: FastAPI, get_handler: Callable[[], AgentHandler], *, list_: str, get: str, delete: str,
                     store: str = "", compare: str = "", path: str = "/models") -> None:
    """Endpoints for an agent's stored results, given the intents that serve them."""
    def run(intent: str, **payload) -> dict:
        return output_of(get_handler().handle(AgentRequest(intent=intent, payload=payload)))

    @app.get(path)
    def list_stored() -> dict:
        return run(list_)

    @app.get(path + "/{ref}")
    def get_stored(ref: str) -> dict:
        return run(get, ref=ref)

    @app.delete(path + "/{ref}")
    def delete_stored(ref: str) -> dict:
        return run(delete, ref=ref)

    if store:
        @app.post(path)
        def store_model(body: NewModel) -> dict:
            return run(store, **body.model_dump())

    if compare:
        @app.post(path + "/compare")
        def compare_models(body: Comparison) -> dict:
            return run(compare, **body.model_dump(exclude_none=True))


# --- running it --------------------------------------------------------------------------------
def _local(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def serve(app: FastAPI, port: int, *, has_token: bool = True) -> None:
    """Run a service on this machine only, unless ``AGENT_HOST`` says otherwise. Other machines are let
    in only if an API token protects it. ``has_token=False``: an app that does not check the token."""
    import uvicorn  # noqa: PLC0415

    host = os.getenv("AGENT_HOST") or "127.0.0.1"
    if not _local(host):
        if not has_token:
            log.warning("%s is reachable from other machines on port %s, without any login.", app.title, port)
        elif not os.getenv("AGENT_API_TOKEN"):
            raise SystemExit(f"AGENT_HOST={host} opens this service to other machines: set AGENT_API_TOKEN too.")
    uvicorn.run(app, host=host, port=port)
