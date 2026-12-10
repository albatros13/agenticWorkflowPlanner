"""Petri net viewer demo: browse, upload and simulate PNML nets in the browser.

    uv run uvicorn agents.petri_net_generator.demo.main:app --port 8210     # open http://localhost:8210

* lists the nets saved by the Petri net generator (``storage/runs/<pnml_ref>/net.pnml``;
  ``PETRI_NET_RUNS_DIR`` overrides), deletes them on request, and accepts any uploaded or pasted
  ``.pnml``, which can be added to the saved nets;
* converts a saved ``text_to_bpmn`` run into a net on demand (same path as ``from_bpmn_run``);
* shows which nets were made from which ``text_to_bpmn`` run, and compares two saved nets;
* draws the net with Graphviz (in the browser via WebAssembly; ``POST /api/svg`` is a server-side
  fallback when the ``dot`` binary is installed) and plays the token game: click an enabled
  transition to fire it (PM4Py semantics).

The API is stateless: the client sends the PNML (or a saved net's ``ref``) and the current
marking with every request.
"""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from demo_ui import mount_demo_ui

from agents.text_to_bpmn.pipeline.config import Settings
from agents.text_to_bpmn.pipeline.llm.base import LLMError
from agents.text_to_bpmn.shaping import default_provider

from ..agent import PetriNetGeneratorHandler
from ..compare import compare_nets, explain_nets
from ..from_bpmn_run import convert_run, default_runs_dir, list_runs
from ..generator import sha256
from ..uploads import store_pnml
from .view import PnmlError, build_view, fire, parse_pnml, to_dot

STATIC_DIR = Path(__file__).resolve().parent / "static"
_REF = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

app = FastAPI(title="Petri net viewer")
_handler = PetriNetGeneratorHandler()  # resolves the runs folder (PETRI_NET_RUNS_DIR / agent storage)


def _runs() -> Path:
    return _handler._runs()


def _net_path(ref: str) -> Path:
    if not _REF.match(ref):
        raise HTTPException(400, "invalid net reference")
    path = _runs() / ref / "net.pnml"
    if not path.is_file():
        raise HTTPException(404, f"no saved net {ref!r}")
    return path


class NetSource(BaseModel):
    pnml: str | None = None
    ref: str | None = None
    rankdir: Literal["LR", "TB"] = "LR"

    @model_validator(mode="after")
    def _one_source(self):
        if bool(self.pnml) == bool(self.ref):
            raise ValueError("provide exactly one of 'pnml' or 'ref'")
        return self

    def load(self):
        text = self.pnml if self.pnml else _net_path(self.ref).read_bytes()
        try:
            return parse_pnml(text)
        except PnmlError as exc:
            raise HTTPException(422, str(exc)) from exc

    def name(self) -> str:
        if not self.ref:
            return ""
        resp = _runs() / self.ref / "response.json"
        if resp.is_file():
            return json.loads(resp.read_text(encoding="utf-8")).get("process_name", "")
        return ""


class ViewRequest(NetSource):
    marking: dict[str, int] | None = None
    analyze: bool = True


class FireRequest(NetSource):
    marking: dict[str, int] | None = None
    transition: str = Field(min_length=1)


class StoreRequest(BaseModel):
    pnml: str = Field(min_length=1)
    name: str = Field(default="", max_length=200)


class ConvertRequest(BaseModel):
    run_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    source: Literal["bpmn", "ir"] = "bpmn"


class CompareRequest(BaseModel):
    a: str = Field(min_length=1)
    b: str = Field(min_length=1)


class SvgRequest(BaseModel):
    dot: str = Field(min_length=1, max_length=2_000_000)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "server_svg": shutil.which("dot") is not None}


def _bpmn_hashes() -> dict[str, tuple[str, set[str]]]:
    """Of each text_to_bpmn run: the hash of its current BPMN, and those of all its versions."""
    def of(path: Path) -> str:
        try:
            return sha256(json.loads(path.read_text(encoding="utf-8"))["data"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return ""

    root = default_runs_dir()
    if not root.is_dir():
        return {}
    return {run.name: (of(run / "bpmn.json"), {of(p) for p in run.glob("bpmn*.json")} - {""})
            for run in root.iterdir() if (run / "bpmn.json").is_file()}


def _source(response: dict, models: dict[str, tuple[str, set[str]]]) -> tuple[str | None, bool | None]:
    """The text_to_bpmn run a net was made from, and whether that still has the same BPMN (None: not
    known). A net that does not name its run (the coordinator's) is recognized by the BPMN it was made from."""
    digest, run_id = response.get("source_sha256"), response.get("source_run_id")
    if not run_id and digest:
        run_id = next((r for r, (_, versions) in sorted(models.items()) if digest in versions), None)
    current = models[run_id][0] == digest if run_id in models and digest else None
    return run_id, current


@app.get("/api/nets")
def nets() -> dict:
    """Nets saved by the generator, newest first."""
    rows = []
    root = _runs()
    models = _bpmn_hashes()
    if root.is_dir():
        for run in root.iterdir():
            pnml = run / "net.pnml"
            if not pnml.is_file():
                continue
            row = {"ref": run.name, "name": "", "input_type": "", "soundness": None, "summary": None,
                   "source_run_id": None, "source_current": None,
                   "modified": pnml.stat().st_mtime}
            resp = run / "response.json"
            if resp.is_file():
                try:
                    d = json.loads(resp.read_text(encoding="utf-8"))
                    row.update(name=d.get("process_name", ""), input_type=d.get("input_type", ""),
                               soundness=(d.get("validation") or {}).get("soundness"), summary=d.get("net_summary"))
                    row["source_run_id"], row["source_current"] = _source(d, models)
                except ValueError:
                    pass
            rows.append(row)
    rows.sort(key=lambda r: r["modified"], reverse=True)
    return {"runs_dir": str(root), "nets": rows}


@app.post("/api/nets")
def store_net(req: StoreRequest) -> dict:
    """Add an uploaded or pasted net to the saved ones: ``{ref}``."""
    try:
        return {"ref": store_pnml(req.pnml, _runs(), name=req.name)}
    except PnmlError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/nets/{ref}/pnml")
def net_pnml(ref: str) -> PlainTextResponse:
    return PlainTextResponse(_net_path(ref).read_text(encoding="utf-8"), media_type="application/xml",
                             headers={"Content-Disposition": f'attachment; filename="{ref}.pnml"'})


@app.delete("/api/nets/{ref}")
def delete_net(ref: str) -> dict:
    """Delete a saved net: its whole run folder (PNML, response and IR)."""
    run = _net_path(ref).parent
    try:
        shutil.rmtree(run)
    except OSError as exc:
        raise HTTPException(500, f"could not delete net {ref!r}: {exc.strerror or exc}") from exc
    return {"deleted": ref}


@app.post("/api/view")
def view(req: ViewRequest) -> dict:
    parsed = req.load()
    try:
        return build_view(parsed, req.marking, rankdir=req.rankdir, analyze=req.analyze, name=req.name())
    except PnmlError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/fire")
def fire_transition(req: FireRequest) -> dict:
    parsed = req.load()
    try:
        marking = fire(parsed, req.marking, req.transition)
        return build_view(parsed, marking, rankdir=req.rankdir, analyze=False, name=req.name())
    except PnmlError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get("/api/bpmn_runs")
def bpmn_runs() -> dict:
    """text_to_bpmn runs that have a BPMN model and can be converted."""
    root = default_runs_dir()
    return {"runs_dir": str(root), "runs": list(reversed(list_runs(root)))}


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
    # A net that fails the checks is saved all the same; it is shown along with what is wrong.
    if out.get("status") != "succeeded" and not out.get("pnml_ref"):
        raise HTTPException(422, result.get("error") or f"conversion {out.get('status')}")
    return {"ref": out["pnml_ref"], "name": out.get("process_name", ""), "warnings": out.get("warnings", []),
            "errors": out.get("errors", [])}


def _load_two(a: str, b: str):
    nets = [NetSource(ref=ref) for ref in (a, b)]
    return nets, [net.load() for net in nets]


@app.get("/api/compare")
def compare(a: str, b: str) -> dict:
    """Two saved nets (``a``, ``b``: name and coloured drawing) and their ``comparison``."""
    sources, nets = _load_two(a, b)
    comparison = compare_nets(*nets)
    out: dict = {"comparison": comparison}
    for side, source, net in zip("ab", sources, nets):
        marks = {}
        for row in [r for what in ("transitions", "places", "arcs") for r in comparison[what]]:
            if row["status"] != "matched" and row[side]:
                key = row[side]["key"]
                marks[tuple(key) if isinstance(key, list) else key] = (
                    "different" if row["status"] == "different" else "missing")
        out[side] = {"ref": source.ref, "name": source.name(),
                     "dot": to_dot(net, net.initial, set(), marks=marks)}
    return out


@app.post("/api/compare/explain")
def explain(req: CompareRequest) -> dict:
    """The differences between two saved nets in the LLM's words: ``{explanation, provider}``."""
    sources, nets = _load_two(req.a, req.b)
    try:
        provider = _select_provider()
    except LLMError as exc:
        raise HTTPException(503, str(exc)) from exc
    try:
        explanation = explain_nets(provider, *nets, name_a=sources[0].name(), name_b=sources[1].name(),
                                   max_tokens=Settings.from_env().max_tokens)
    except LLMError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {"explanation": explanation, "provider": provider.name}


def _select_provider():
    """The LLM that explains differences (overridable in tests via monkeypatch)."""
    return default_provider()


@app.post("/api/svg")
def svg(req: SvgRequest) -> Response:
    """Server-side rendering fallback (needs the Graphviz ``dot`` binary)."""
    if shutil.which("dot") is None:
        raise HTTPException(503, "Graphviz 'dot' is not installed on the server")
    import graphviz  # noqa: PLC0415 - installed with PM4Py

    dot = req.dot
    if "layout=neato" in dot:  # pinned PNML positions; fall back to automatic layout without neato
        try:
            return Response(graphviz.Source(dot, engine="neato").pipe(format="svg", quiet=True),
                            media_type="image/svg+xml")
        except Exception:
            dot = re.sub(r"\s*graph \[layout=neato[^\]]*\];", "\n  graph [rankdir=LR];", dot)
            dot = re.sub(r', pos="[^"]*"', "", dot)
    try:
        data = graphviz.Source(dot, engine="dot").pipe(format="svg", quiet=True)
    except Exception as exc:  # graphviz.ExecutableNotFound / CalledProcessError
        raise HTTPException(422, f"Graphviz failed: {exc}") from exc
    return Response(data, media_type="image/svg+xml")


@app.get("/")
def index() -> FileResponse:
    # no-cache: browsers revalidate (cheap 304) instead of showing a stale page after an update
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


mount_demo_ui(app)
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
