"""The versions of the model in a run: history, undo / redo, and cloning a version to a new run.

The artifact store keeps every version of every artifact (``ir.v2.json``), and ``<name>.json`` is the
current one. ``history.json`` records which artifact files make up each version of the model, so going
to a version means copying its files to ``<name>.json``: whatever reads a run sees the current version.

Nothing is ever discarded. A version knows its ``parent`` (undo) and the child to go to from it
(``next``, redo), so changing the model after an undo starts a branch, and the versions that were
undone can still be chosen. A run without ``history.json`` has one version.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

from agents.contract.operations import Conflict
from agents.runs import new_run_id

from .pipeline.pipeline.artifacts import ArtifactStore
from .runs import RunNotFoundError, _artifact, _run_path, display_name, runs_dir
from .terms import ARTIFACT as TERM_MAPPINGS

# What differs between versions. The source document, its chunks and its terms are the same for all.
ARTIFACTS = ("evidence", "ir", "bpmn", "dmn")

_lock = threading.RLock()


class VersionConflict(Conflict):
    """The model is not (or no longer) at the version that the request is about."""


def _write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read(run: Path) -> dict:
    return _artifact(run, "history") or {
        "current": 1,
        "versions": [{"version": 1, "parent": None, "next": None, "request": "", "summary": "",
                      "saved_at": (_artifact(run, "bpmn") or {}).get("saved_at", "")}]}


def _get(data: dict, version: int) -> dict:
    found = next((v for v in data["versions"] if v["version"] == version), None)
    if found is None:
        raise VersionConflict(f"The model has no version {version}.")
    return found


def history(run_id: str, root: Path | None = None) -> dict:
    """``{current, undo, redo, versions}``; ``undo`` / ``redo`` is the version to go to, or None."""
    data = _read(_run_path(run_id, root))
    now = _get(data, data["current"])
    return {"current": data["current"], "undo": now["parent"], "redo": now["next"],
            "versions": [{k: v[k] for k in ("version", "parent", "request", "summary", "saved_at")}
                         for v in data["versions"]]}


def _current_files(run: Path) -> dict[str, str | None]:
    """The versioned file that each current artifact is a copy of."""
    files: dict[str, str | None] = {}
    for name in ARTIFACTS:
        current = run / f"{name}.json"
        if not current.is_file():
            files[name] = None
            continue
        content = current.read_bytes()
        same = [p.name for p in run.glob(f"{name}.v*.json") if p.read_bytes() == content]
        if not same:  # changed outside the store
            number = 1 + len(list(run.glob(f"{name}.v*.json")))
            (run / f"{name}.v{number}.json").write_bytes(content)
            same = [f"{name}.v{number}.json"]
        files[name] = same[0]
    return files


def add_version(run_id: str, staged: ArtifactStore, *, base: int, request: str, summary: str,
                root: Path | None = None) -> int:
    """Make the model in ``staged``, which was derived from version ``base``, the current version."""
    with _lock:
        run = _run_path(run_id, root)  # it may have been deleted meanwhile
        data = _read(run)
        if data["current"] != base:
            raise VersionConflict("The model was changed in the meantime.")
        parent = _get(data, base)
        parent.setdefault("files", None)
        if parent["files"] is None:
            parent["files"] = _current_files(run)
        store, files = ArtifactStore(run), {}
        for name in ARTIFACTS:
            record = _artifact(staged.run_dir, name)
            files[name] = store.save(name, record["data"], meta=record["meta"]).name if record else None
        if files["dmn"] is None:
            (run / "dmn.json").unlink(missing_ok=True)
        number = 1 + max(v["version"] for v in data["versions"])
        data["versions"].append({"version": number, "parent": base, "next": None, "request": request,
                                 "summary": summary, "saved_at": _now(), "files": files})
        parent["next"] = data["current"] = number
        _write(run / "history.json", json.dumps(data, indent=2))
        return number


def go_to(run_id: str, version: int, *, base: int | None = None, root: Path | None = None) -> None:
    """Make ``version`` the current one. ``base``: the version that the caller takes for current."""
    with _lock:
        run = _run_path(run_id, root)
        data = _read(run)
        if base is not None and data["current"] != base:
            raise VersionConflict("The model was changed in the meantime.")
        target = _get(data, version)
        if version == data["current"]:
            return
        for name in ARTIFACTS:
            file = target["files"].get(name)
            if file:
                _write(run / f"{name}.json", (run / file).read_text(encoding="utf-8"))
            else:
                (run / f"{name}.json").unlink(missing_ok=True)
        data["current"] = version
        while target["parent"] is not None:  # so that undo and then redo leads back here
            parent = _get(data, target["parent"])
            parent["next"] = target["version"]
            target = parent
        _write(run / "history.json", json.dumps(data, indent=2))


class VersionStore(ArtifactStore):
    """A version of a run's model, to read it whether or not it is the current one."""

    def __init__(self, run: Path, version: int):
        super().__init__(run)
        self._files = _get(_read(run), version).get("files") or {}

    def _file(self, name: str) -> Path | None:
        if name not in self._files:
            return self.run_dir / f"{name}.json"
        return self.run_dir / self._files[name] if self._files[name] else None

    def record(self, name: str) -> dict | None:
        path = self._file(name)
        return json.loads(path.read_text(encoding="utf-8")) if path and path.is_file() else None

    def has(self, name: str) -> bool:
        path = self._file(name)
        return path is not None and path.is_file()

    def load(self, name: str):
        record = self.record(name)
        return record["data"] if record else None


def find_version(run_ids: list[str], bpmn_xml: str, root: Path | None = None) -> VersionStore | None:
    """The version, in any of these runs, whose BPMN is ``bpmn_xml``."""
    for run_id in reversed(run_ids):
        try:
            run = _run_path(run_id, root)
        except RunNotFoundError:
            continue
        for v in reversed(_read(run)["versions"]):
            store = VersionStore(run, v["version"])
            if store.load("bpmn") == bpmn_xml:
                return store
    return None


def clone(run_id: str, version: int, *, name: str = "", root: Path | None = None) -> str:
    """Copy a version of the model to a run of its own, called ``name``; returns the new run id."""
    root = root or runs_dir()
    with _lock:
        source = VersionStore(_run_path(run_id, root), version)
        new_id = new_run_id()
        target = ArtifactStore.new_run(root, new_id)
        # The BPMN last: a folder is a stored run once it has one.
        for artifact in ("document", "chunks", "evidence", "ir", TERM_MAPPINGS, "dmn"):
            record = source.record(artifact)
            if record:
                target.save(artifact, record["data"], meta=record.get("meta"))
        target.save("origin", {"run_id": run_id, "version": version,
                               "name": name.strip() or display_name(source.run_dir)})
        bpmn = source.record("bpmn")
        target.save("bpmn", bpmn["data"], meta=bpmn.get("meta"))
    return new_id


# --- conversation ----------------------------------------------------------------------------
def chat_log(run_id: str, root: Path | None = None) -> list[dict]:
    """The conversation about the run's model: ``{role, text, at, version}``. ``version`` is the one
    that the answer made, if any."""
    data = _artifact(_run_path(run_id, root), "chat")
    return data["messages"] if data else []


def add_to_chat(run_id: str, question: str, reply: str, *, version: int | None, root: Path | None = None) -> None:
    with _lock:
        run = _run_path(run_id, root)
        messages = chat_log(run_id, root)
        messages += [{"role": "user", "text": question, "at": _now(), "version": None},
                     {"role": "assistant", "text": reply, "at": _now(), "version": version}]
        _write(run / "chat.json", json.dumps({"messages": messages}, indent=2))
