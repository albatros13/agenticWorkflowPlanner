"""The saved Petri nets: list, read and delete them."""
from __future__ import annotations

import json
from pathlib import Path

from agents import runs
from agents.contract.operations import NotFound

NET_FILE = "net.pnml"


def net_path(root: Path, ref: str) -> Path:
    path = root / ref / NET_FILE if runs.is_run_id(ref) else None
    if path is None or not path.is_file():
        raise NotFound(f"no saved net {ref!r}")
    return path


def read_net(root: Path, ref: str) -> tuple[str, dict]:
    """A saved net: its PNML, and the response that was saved with it."""
    path = net_path(root, ref)
    return path.read_text(encoding="utf-8"), _response(path.parent)


def _response(run: Path) -> dict:
    try:
        data = json.loads((run / "response.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def delete_net(root: Path, ref: str) -> None:
    net_path(root, ref)
    runs.delete_run(root, ref, NET_FILE)


def list_nets(root: Path) -> list[dict]:
    """The saved nets, newest first. ``source_current``: whether the text_to_bpmn run that a net was
    made from still has the same BPMN (None: not known)."""
    rows, models = [], _bpmn_hashes()
    for path in root.glob(f"*/{NET_FILE}") if root.is_dir() else ():
        d = _response(path.parent)
        run_id, current = _source(d, models)
        rows.append({"ref": path.parent.name, "name": d.get("process_name", ""), "input_type": d.get("input_type", ""),
                     "soundness": (d.get("validation") or {}).get("soundness"), "summary": d.get("net_summary"),
                     "source_run_id": run_id, "source_current": current, "modified": path.stat().st_mtime})
    return sorted(rows, key=lambda r: r["modified"], reverse=True)


def _bpmn_hashes() -> dict[str, tuple[str, set[str]]]:
    """Of each text_to_bpmn run: the hash of its current BPMN, and those of all its versions."""
    from .from_bpmn_run import default_runs_dir  # noqa: PLC0415 - it imports the agent, which imports this
    from .generator import sha256  # noqa: PLC0415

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
    """The text_to_bpmn run a net was made from, and whether that still has the same BPMN. A net that
    does not name its run (the coordinator's) is recognized by the BPMN it was made from."""
    digest, run_id = response.get("source_sha256"), response.get("source_run_id")
    if not run_id and digest:
        run_id = next((r for r, (_, versions) in sorted(models.items()) if digest in versions), None)
    current = models[run_id][0] == digest if run_id in models and digest else None
    return run_id, current
