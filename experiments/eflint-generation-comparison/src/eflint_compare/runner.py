from __future__ import annotations

import csv
import hashlib
import json
import platform
import random
import statistics
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from importlib.resources import files
from pathlib import Path
from typing import Callable

import pydantic

from . import __version__
from .evaluate import Evaluation, evaluate
from .models import Case, GeneratedSpec, Method, canonical_json
from .prompts import draft_prompt, repair_prompt, system_prompt
from .providers import Provider


@dataclass(frozen=True)
class Config:
    repeats: int = 1
    max_repairs: int = 2
    max_tokens: int = 4096
    order_seed: int = 42
    json_mode: str = "tool"


def _rank(result: Evaluation) -> tuple:
    # Selection and early stopping must NEVER consult held-out outcomes.
    return (result.development_passed, result.static_valid, result.syntax_valid,
            result.format_valid, -len(result.repair_errors))


def _write(path: Path, value) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(canonical_json(value), encoding="utf-8")
    temporary.replace(path)


def run_one(provider: Provider, case: Case, method: Method, repeat: int, config: Config, out: Path) -> dict:
    out.mkdir(parents=True)
    started = time.perf_counter()
    original = draft_prompt(case, method, json_mode=config.json_mode)
    prompt = original
    attempts = []
    best: Evaluation | None = None
    best_index = 0
    infrastructure_error = None
    for index in range(config.max_repairs + 1):
        attempt_dir = out / f"attempt-{index}"
        attempt_dir.mkdir()
        request = dict(system=system_prompt(method), prompt=prompt, method=method,
                       case_id=case.id, max_tokens=config.max_tokens, json_mode=config.json_mode)
        _write(attempt_dir / "request.json", request)
        call_start = time.perf_counter()
        try:
            reply = provider.complete(**request)
        except Exception as exc:  # Isolate provider failure so the paired comparison still completes.
            infrastructure_error = f"{type(exc).__name__}: {exc}"
            attempt = {"index": index, "latency_s": time.perf_counter() - call_start,
                       "infrastructure_error": infrastructure_error, "input_tokens": None, "output_tokens": None}
            attempts.append(attempt)
            _write(attempt_dir / "attempt.json", attempt)
            break
        latency = time.perf_counter() - call_start
        (attempt_dir / "response.txt").write_text(reply.text, encoding="utf-8")
        if reply.error:
            evaluation = Evaluation(tests_total=len(case.test_scenarios), errors=[reply.error], repair_errors=[reply.error])
        else:
            evaluation = evaluate(reply.text, method, case)
        attempt = {"index": index, "latency_s": latency, **asdict(reply), "evaluation": evaluation.to_dict()}
        attempt.pop("text")
        attempts.append(attempt)
        _write(attempt_dir / "attempt.json", attempt)
        if evaluation.source:
            (attempt_dir / "spec.eflint").write_text(evaluation.source, encoding="utf-8")
        if best is None or _rank(evaluation) > _rank(best):
            best, best_index = evaluation, index
        if evaluation.development_passed:
            break
        # Repair the selected best candidate, with development feedback only.
        previous = (out / f"attempt-{best_index}" / "response.txt").read_text(encoding="utf-8")
        prompt = repair_prompt(original, previous, best.repair_errors)
    final = best or Evaluation(tests_total=len(case.test_scenarios))
    first = attempts[0].get("evaluation", {})
    row = {
        "case": case.id, "method": method, "repeat": repeat,
        "first_pass": first.get("passed", False), "final_pass": final.passed,
        "first_syntax_valid": first.get("syntax_valid", False), "final_syntax_valid": final.syntax_valid,
        "final_static_valid": final.static_valid, "development_passed": final.development_passed,
        "tests_passed": final.tests_passed, "tests_total": final.tests_total,
        "calls": len(attempts), "repairs": len(attempts) - 1, "selected_attempt": best_index if best else None,
        "latency_s": sum(a["latency_s"] for a in attempts), "elapsed_s": time.perf_counter() - started,
        "infrastructure_error": infrastructure_error,
    }
    for name in ("input_tokens", "output_tokens"):
        values = [a.get(name) for a in attempts]
        row[name] = sum(values) if all(v is not None for v in values) else None
    row["usage_complete"] = row["input_tokens"] is not None and row["output_tokens"] is not None
    row["attempts"] = attempts
    _write(out / "result.json", row)
    if final.source:
        (out / "selected.eflint").write_text(final.source, encoding="utf-8")
    return row


def summarise(rows: list[dict]) -> dict:
    summary = {}
    for method in ("json", "direct"):
        group = [r for r in rows if r["method"] == method]
        if not group:
            continue
        summary[method] = {
            "runs": len(group),
            **{key + "_rate": sum(r[key] for r in group) / len(group)
               for key in ("first_pass", "final_pass", "first_syntax_valid", "final_syntax_valid")},
            "held_out_scenario_pass_rate": sum(r["tests_passed"] for r in group) / sum(r["tests_total"] for r in group),
            "mean_repairs": statistics.mean(r["repairs"] for r in group),
            "mean_latency_s": statistics.mean(r["latency_s"] for r in group),
            "infrastructure_failures": sum(r["infrastructure_error"] is not None for r in group),
        }
        for name in ("input_tokens", "output_tokens"):
            values = [r[name] for r in group]
            summary[method]["mean_" + name] = statistics.mean(values) if all(v is not None for v in values) else None
    pairs: dict[tuple, dict] = {}
    for row in rows:
        pairs.setdefault((row["case"], row["repeat"]), {})[row["method"]] = row
    paired = dict(both_pass=0, json_only=0, direct_only=0, neither_pass=0, incomplete=0)
    for pair in pairs.values():
        if len(pair) != 2:
            paired["incomplete"] += 1
            continue
        j, d = pair["json"]["final_pass"], pair["direct"]["final_pass"]
        paired["both_pass" if j and d else "json_only" if j else "direct_only" if d else "neither_pass"] += 1
    summary["paired"] = paired
    return summary


def summary_table(report: dict) -> str:
    lines = ["Fixture smoke check (not an LLM benchmark)." if report["mode"] == "fixture" else
             f"LLM benchmark: {report['provider']} / {report['model']}", "",
             "| Method | Runs | First pass | Final pass | Held-out scenarios | Mean repairs | Mean input/output tokens | Mean API seconds |",
             "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for method in ("json", "direct"):
        s = report["summary"].get(method)
        if not s:
            continue
        tokens = "/".join("n/a" if s["mean_" + key] is None else f"{s['mean_' + key]:.0f}"
                          for key in ("input_tokens", "output_tokens"))
        lines.append(f"| {method} | {s['runs']} | {s['first_pass_rate']:.0%} | {s['final_pass_rate']:.0%} | "
                     f"{s['held_out_scenario_pass_rate']:.0%} | {s['mean_repairs']:.2f} | {tokens} | {s['mean_latency_s']:.2f} |")
    lines += ["", "Paired outcomes: " + ", ".join(f"{k}={v}" for k, v in report["summary"]["paired"].items()),
              "", "Pass rates include failed calls. Held-out tests never drive repair or candidate selection."]
    return "\n".join(lines) + "\n"


def _save_report(out: Path, report: dict) -> None:
    report["summary"] = summarise(report["runs"])
    _write(out / "report.json", report)
    (out / "summary.md").write_text(summary_table(report), encoding="utf-8")
    if report["runs"]:
        keys = [k for k in report["runs"][0] if k != "attempts"]
        with (out / "runs.csv").open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=keys, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(report["runs"])


def run(provider: Provider, cases: list[Case], config: Config, out: Path,
        progress: Callable[[str], None] = print) -> dict:
    if config.repeats < 1 or config.max_repairs < 0 or config.max_tokens < 1:
        raise ValueError("repeats/max_tokens must be positive; max_repairs must be nonnegative")
    if config.json_mode not in ("tool", "text"):
        raise ValueError("json_mode must be tool or text")
    if out.exists() and any(out.iterdir()):
        raise ValueError(f"output directory is not empty: {out}; choose a new directory")
    out.mkdir(parents=True, exist_ok=True)
    schedule = [(c, trial) for trial in range(1, config.repeats + 1) for c in cases]
    rng = random.Random(config.order_seed)
    rng.shuffle(schedule)
    jobs = []
    for case, trial in schedule:
        methods = ["json", "direct"]
        rng.shuffle(methods)
        jobs.extend((case, trial, method) for method in methods)
    case_data = [c.model_dump(mode="json") for c in cases]
    _write(out / "cases.json", case_data)
    _write(out / "schema.json", GeneratedSpec.model_json_schema())
    report = {
        "experiment_version": __version__, "mode": "fixture" if provider.name == "fixture" else "live",
        "provider": provider.name, "model": provider.model, "config": asdict(config),
        "temperature": getattr(provider, "temperature", None), "base_url": getattr(provider, "base_url", None),
        "python": platform.python_version(), "pydantic": pydantic.__version__,
        "started_at": datetime.now(timezone.utc).isoformat(), "completed": False,
        "case_sha256": hashlib.sha256(canonical_json(case_data).encode()).hexdigest(),
        "checker_provenance": json.loads((files("eflint_compare") / "_vendor" / "PROVENANCE.json").read_text()),
        "schedule": [{"case": c.id, "repeat": r, "method": m} for c, r, m in jobs], "runs": [],
    }
    _save_report(out, report)
    for n, (case, repeat, method) in enumerate(jobs, 1):
        progress(f"[{n}/{len(jobs)}] {case.id}, repeat {repeat}, {method}")
        row = run_one(provider, case, method, repeat, config, out / case.id / f"repeat-{repeat}" / method)
        report["runs"].append(row)
        _save_report(out, report)
    report["completed"] = True
    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    _save_report(out, report)
    return report
