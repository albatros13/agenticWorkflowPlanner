"""Convert the BPMN model of a ``text_to_bpmn`` storage run into a Petriflow model.

    uv run python -m agents.petriflow_generator.from_bpmn_run                 # list runs
    uv run python -m agents.petriflow_generator.from_bpmn_run 22b4425994a4    # convert one run
    uv run python -m agents.petriflow_generator.from_bpmn_run --all --out models/

Works like ``agents.petri_net_generator.from_bpmn_run``, whose functions for finding runs it uses
(they do not need PM4Py). Each model is saved in this agent's storage (``runs/<petriflow_ref>/``;
``PETRIFLOW_RUNS_DIR`` overrides); ``--out DIR`` also writes ``<run_id>.petriflow.xml`` there.

Exit status: 0 when every run converted, 1 when any failed, 2 for usage errors.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from agents.contract import AgentRequest
from agents.petri_net_generator.from_bpmn_run import _artifact, _process_name, default_runs_dir, list_runs, resolve_run
from agents.runs import is_run_id

from .agent import GENERATE_PETRIFLOW, PetriflowGeneratorHandler

_SOURCE = {"bpmn": ("bpmn", "bpmn_xml"), "ir": ("ir", "text_to_bpmn_ir")}  # artifact, input type


def convert_run(run: Path, *, source: str = "bpmn", handler: PetriflowGeneratorHandler | None = None) -> dict:
    """Convert one run; returns the agent result as a dict (``status``, ``output``, ``error``)."""
    artifact, input_type = _SOURCE[source]
    data = _artifact(run, artifact)
    if not data:
        raise FileNotFoundError(f"run {run.name!r} has no {artifact}.json artifact")
    payload = {"input_type": input_type, input_type: data, "model_name": _process_name(run) or None,
               "source_run_id": run.name if is_run_id(run.name) else None}
    result = (handler or PetriflowGeneratorHandler()).handle(
        AgentRequest(intent=GENERATE_PETRIFLOW, correlation_id=f"from-run-{run.name}", payload=payload))
    return result.model_dump(mode="json")


def _describe(run_id: str, result: dict) -> str:
    out = result.get("output") or {}
    if out.get("status") != "succeeded":
        return f"{run_id}: FAILED  {result.get('error')}"
    n, v = out["model_summary"], out["validation"]
    lines = [f"{run_id}: OK  {n['transitions']} transitions, {n['places']} places, {len(n['roles'])} roles; "
             f"soundness {v['soundness']}: {v['soundness_detail']}"]
    lines += [f"    {f['severity']} {f['code']}: {f['message']}" for f in (*v["findings"], *out["warnings"])]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m agents.petriflow_generator.from_bpmn_run",
                                description="Convert text_to_bpmn storage runs into Petriflow models.")
    p.add_argument("runs", nargs="*", help="run ids or run folder paths; none = list the available runs")
    p.add_argument("--all", action="store_true", help="convert every run that has a BPMN model")
    p.add_argument("--source", choices=tuple(_SOURCE), default="bpmn",
                   help="convert the BPMN XML (bpmn.json, default) or the graph IR (ir.json)")
    p.add_argument("--out", type=Path, help="also write <run_id>.petriflow.xml into this folder")
    p.add_argument("--runs-dir", type=Path, default=None, help="text_to_bpmn runs folder (default: RUNS_DIR or agent storage)")
    args = p.parse_args(argv)
    runs_dir = args.runs_dir or default_runs_dir()

    if not args.runs and not args.all:
        rows = list_runs(runs_dir)
        print(f"text_to_bpmn runs in {runs_dir}:" if rows else f"No text_to_bpmn runs with a BPMN model in {runs_dir}.")
        for r in rows:
            print(f"  {r['run_id']}  {r['saved_at']}  {r['process']}")
        return 0

    handler, failures = PetriflowGeneratorHandler(), 0
    try:
        runs = ([runs_dir / r["run_id"] for r in list_runs(runs_dir)] if args.all
                else [resolve_run(ref, runs_dir) for ref in args.runs])
        for run in runs:
            result = convert_run(run, source=args.source, handler=handler)
            print(_describe(run.name, result))
            out = result.get("output") or {}
            if out.get("status") != "succeeded":
                failures += 1
                continue
            print(f"    saved: {handler.runs() / out['petriflow_ref']}/model.xml")
            if args.out:
                args.out.mkdir(parents=True, exist_ok=True)
                (args.out / f"{run.name}.petriflow.xml").write_text(out["petriflow"], encoding="utf-8")
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 1 if failures else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
