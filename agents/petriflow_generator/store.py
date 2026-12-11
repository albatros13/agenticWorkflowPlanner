"""The saved Petriflow models: list, read and delete them."""
from __future__ import annotations

import json
from pathlib import Path

from agents import runs
from agents.contract.operations import NotFound
from agents.text_to_bpmn.runs import runs_dir as bpmn_runs_dir

from .generator import MODEL_FILE, sha256


def model_path(root: Path, ref: str) -> Path:
    path = root / ref / MODEL_FILE if runs.is_run_id(ref) else None
    if path is None or not path.is_file():
        raise NotFound(f"no saved Petriflow model {ref!r}")
    return path


def read_model(root: Path, ref: str) -> tuple[str, dict]:
    """A saved model: its XML, and the response that was saved with it."""
    path = model_path(root, ref)
    return path.read_text(encoding="utf-8"), _response(path.parent)


def _response(run: Path) -> dict:
    try:
        data = json.loads((run / "response.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def delete_model(root: Path, ref: str) -> None:
    model_path(root, ref)
    runs.delete_run(root, ref, MODEL_FILE)


def list_models(root: Path) -> list[dict]:
    """The saved models, newest first. ``source_current``: whether the run that a model was made from
    still has the same BPMN (None: not known)."""
    rows, hashes = [], _bpmn_hashes()
    for path in root.glob(f"*/{MODEL_FILE}") if root.is_dir() else ():
        d = _response(path.parent)
        run_id, digest = d.get("source_run_id"), d.get("source_sha256")
        rows.append({"ref": path.parent.name, "name": d.get("process_name", ""), "input_type": d.get("input_type", ""),
                     "soundness": (d.get("validation") or {}).get("soundness"), "summary": d.get("model_summary"),
                     "source_run_id": run_id,
                     "source_current": hashes[run_id] == digest if digest and run_id in hashes else None,
                     "modified": path.stat().st_mtime})
    return sorted(rows, key=lambda r: r["modified"], reverse=True)


def _bpmn_hashes() -> dict[str, str]:
    """The hash of the current BPMN of each text_to_bpmn run."""
    root, hashes = bpmn_runs_dir(), {}
    for path in root.glob("*/bpmn.json") if root.is_dir() else ():
        try:
            hashes[path.parent.name] = sha256(json.loads(path.read_text(encoding="utf-8"))["data"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    return hashes
