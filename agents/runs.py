"""Where each agent keeps its runs, and how a run id is validated — shared by every agent.

A run is one folder ``<runs root>/<run_id>/`` of JSON/text artifacts. The root is an explicit
override (constructor argument, used by tests), else the agent's env var (ops), else
``runs`` in the agent's private storage (``config/storage.json``).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from pathlib import Path

from agents.storage import agent_storage

# Run folder names: what ``new_run_id`` produces, and nothing that can leave the runs root.
RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def new_run_id() -> str:
    return uuid.uuid4().hex[:12]


def runs_root(agent: str, env_var: str, override: Path | None = None) -> Path:
    if override is not None:
        return Path(override)
    env = os.getenv(env_var)
    return Path(env) if env else agent_storage(agent).path("runs")


def is_run_id(run_id: str | None) -> bool:
    return isinstance(run_id, str) and bool(RUN_ID.match(run_id))


def read_json(path: Path) -> dict | None:
    """The JSON object in ``path``, or None when the file does not exist."""
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def delete_run(root: Path, run_id: str, marker: str) -> None:
    """Delete the run's whole folder. KeyError unless it is a run: a folder holding ``marker``."""
    if not is_run_id(run_id):
        raise KeyError(f"invalid run id {run_id!r}")
    run = root / run_id
    if not (run / marker).is_file():
        raise KeyError(f"no stored run {run_id!r}")
    shutil.rmtree(run)


def matching_run(root: Path, run_ids: list[str], current: str, filename: str,
                 *, wrapped_json: bool = False) -> Path:
    """Find the current artifact among this project's runs in the owning agent's storage."""
    for run_id in reversed(run_ids):
        if not is_run_id(run_id):
            continue
        run = root / run_id
        try:
            report = read_json(run / "report.json") or {}
            revision_status = read_json(run / "revision_status.json") or {}
            if (report.get("status", "succeeded") != "succeeded" or
                    revision_status.get("data", {}).get("status", "succeeded") != "succeeded"):
                continue
            saved = (run / filename).read_text(encoding="utf-8")
            if wrapped_json:
                saved = json.loads(saved)["data"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if saved == current:
            return run
    raise ValueError("No saved generation run matches the project's current artifact. "
                     "Generate it in this project first; editing requires its original context.")
