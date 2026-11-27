"""Cross-agent hand-off of a project's current model, kept in the *shared* storage area.

Agents never read each other's private storage. When the text->BPMN agent produces a model, the
coordinator places a copy of the BPMN XML here (``<root>/<project_id>/model.bpmn``) so that a
downstream agent (e.g. the Petri net generator) can be handed "the project's model" later without
re-generating it from text.

The same area holds the other per-project artifacts downstream agents consume: the Petri net
(``model.pnml``, from the Petri net generator) and the eFLINT verification inputs supplied by the
user (``spec.eflint``, ``rules.qr``, ``checks.analysis``), so "verify again" needs no re-upload.
"""
from __future__ import annotations

import os
import hashlib
import json
import shutil
from pathlib import Path

from agents.storage import safe_id, shared_storage
from agents.file_lock import file_lock


BPMN = "model.bpmn"
PNML = "model.pnml"
PETRI_NET_TEXT = "model.pn"
EFLINT = "spec.eflint"
QUALIFICATION = "rules.qr"
ANALYSIS = "checks.analysis"
PROPERTIES_LTL = "properties.ltl"
PROPERTIES_ACCEPTED = "properties-accepted.json"
PROPERTIES_RESULT = "properties-result.json"
QUALIFICATION_STALE = "qualification-stale.txt"
WORKBENCH = "workbench.json"


def normalized(content: str | None) -> str | None:
    return content.replace('\r\n', '\n').strip().lstrip('\ufeff').strip() if content is not None else None


def record_hash(value) -> str:
    """Hash for the coordinator's own approval and conversation records (accepted rules, property
    approvals, conversation artifact snapshots). It must stay byte-identical to the fingerprint
    those records were first written with, so that saved projects keep matching."""
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def revision(content: str | None) -> str:
    return hashlib.sha256(normalized(content).encode()).hexdigest() if content is not None else 'absent'


class ModelHandoff:
    def __init__(self, root: Path | None = None):
        if root is None:
            env = os.getenv("HANDOFF_DIR")
            root = Path(env) if env else shared_storage().path("projects")
        self.root = Path(root)

    def _dir(self, project_id: str) -> Path:
        return self.root / safe_id(project_id, "project id")

    def _path(self, project_id: str, filename: str = BPMN) -> Path:
        return self._dir(project_id) / safe_id(filename, "artifact name")

    def save(self, project_id: str, filename: str, content: str) -> None:
        path = self._path(project_id, filename)
        with self.locked(project_id):
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + '.tmp')
            tmp.write_text(content, encoding="utf-8")
            os.replace(tmp, path)

    def load(self, project_id: str, filename: str) -> str | None:
        path = self._path(project_id, filename)
        return path.read_text(encoding="utf-8") if path.exists() else None

    def discard(self, project_id: str, filename: str) -> None:
        with self.locked(project_id):
            self._path(project_id, filename).unlink(missing_ok=True)

    def locked(self, project_id: str):
        return file_lock(self.root / '.locks' / (safe_id(project_id) + '.lock'))

    def snapshot(self, project_id: str) -> tuple:
        with self.locked(project_id):
            return tuple(self.load(project_id, name) for name in
                         (BPMN, PNML, PETRI_NET_TEXT, EFLINT, QUALIFICATION, ANALYSIS, QUALIFICATION_STALE,
                          "qualification-accepted.json", PROPERTIES_LTL, PROPERTIES_ACCEPTED))

    def invalidate_after_edit(self, project_id: str, filename: str) -> None:
        if filename == BPMN:
            self.discard(project_id, PNML)
            self.discard(project_id, PETRI_NET_TEXT)
        if filename in (EFLINT, PROPERTIES_LTL):
            self.discard(project_id, PROPERTIES_RESULT)
        if filename in (BPMN, PNML, PETRI_NET_TEXT, EFLINT, 'legal_text', 'description') and self.load(project_id, QUALIFICATION):
            self.save(project_id, QUALIFICATION_STALE,
                      f"{filename} changed; reassess qualification rules before verification.")

    def save_bpmn(self, project_id: str, bpmn_xml: str) -> None:
        self.save(project_id, BPMN, bpmn_xml)

    def load_bpmn(self, project_id: str) -> str | None:
        return self.load(project_id, BPMN)

    def remove(self, project_id: str) -> None:
        with self.locked(project_id):
            shutil.rmtree(self._dir(project_id), ignore_errors=True)
