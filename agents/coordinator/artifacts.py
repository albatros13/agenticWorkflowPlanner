"""Project model imports for the UI, without generation or verification calls."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

from . import handoff as H
from .commands.qualification import conversation_ref, set_conversation_ref


_BPMN_NS = 'http://www.omg.org/spec/BPMN/20100524/MODEL'
_LABELS = {'eflint': 'eFLINT specification', 'petri_net': 'Petri net', 'bpmn': 'BPMN model'}


def _model_source(kind: str, source: str) -> tuple[str, str]:
    """Basic format checks; full language/semantic validation remains a separate operation."""
    if kind not in _LABELS:
        raise ValueError('Choose eFLINT, Petri net, or BPMN.')
    source = source.strip().lstrip('\ufeff').strip()
    if not source:
        raise ValueError('Choose a model file or paste its source first.')
    if source.startswith('```'):
        raise ValueError('Paste the model source without Markdown code fences.')
    if kind == 'eflint':
        return H.EFLINT, source + '\n'
    if kind == 'petri_net' and not source.startswith('<'):
        if not (re.search(r'^\s*place\s+\S+', source, re.M) and
                re.search(r'^\s*transition\s+\S+', source, re.M)):
            raise ValueError('Use PNML XML or a textual .pn net with place and transition declarations.')
        return H.PETRI_NET_TEXT, source + '\n'
    if re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', source, re.I):
        raise ValueError('Use self-contained model XML without DTD or entity declarations.')
    try:
        root = ET.fromstring(source)
    except ET.ParseError as exc:
        raise ValueError(f'The model is not well-formed XML: {exc}') from exc
    if kind == 'bpmn':
        if root.tag != f'{{{_BPMN_NS}}}definitions' or root.find(f'{{{_BPMN_NS}}}process') is None:
            raise ValueError('Expected BPMN 2.0 definitions containing a process in the BPMN model namespace.')
        return H.BPMN, source + '\n'
    if root.tag.rsplit('}', 1)[-1] != 'pnml' or not any(child.tag.rsplit('}', 1)[-1] == 'net' for child in root):
        raise ValueError('Expected a PNML document containing a net.')
    return H.PNML, source + '\n'


class RevisionConflict(ValueError):
    """An editor is based on an older saved artifact."""


class ProjectArtifacts:
    def project_artifacts(self, project) -> dict:
        """Presence and format, without returning potentially large model sources."""
        files = {'eflint': (H.EFLINT,), 'petri_net': (H.PNML, H.PETRI_NET_TEXT), 'bpmn': (H.BPMN,)}
        return {kind: next((name for name in names if self.handoff and
                           self.handoff.load(project.id, name) is not None), None)
                for kind, names in files.items()}

    def import_artifact(self, user_id, project_id, kind, source, expected_revision=None):
        intent = 'import_artifact'
        project = self._load(user_id, project_id)
        if project is None:
            return self._no_project(intent)
        if not self.handoff:
            return self._refused(project, intent, 'Shared artifact storage is unavailable.')
        with self.store.locked(user_id, project_id), self.handoff.locked(project_id):
            project = self._load(user_id, project_id)
            if project is None:
                return self._no_project(intent)
            if project.state == 'RETIRED':
                return self._refused(project, intent, 'Cannot add models to a retired project.')
            if not self.machine.can(project.state, 'reviseDescription'):
                return self._refused(project, intent, 'Adding models is not allowed in this project state.')
            try:
                filename, content = _model_source(kind, source)
            except ValueError as exc:
                return self._refused(project, intent, str(exc))
            if expected_revision is not None:
                self._expect_revisions(project, {kind: expected_revision})
            if not self._replace_model(project, intent, filename, content):
                return self._ok(project, intent, f'This {_LABELS[kind]} is already saved in the project.')
            self.store.save(project)
            return self._ok(project, intent, f"Saved the {_LABELS[kind]} to project '{project.name}'.")

    def _replace_model(self, project, intent, filename, content, *, summary=None, revise=True) -> bool:
        """Make ``content`` the project's ``filename``, exactly as an import does; whether it changed.

        Call it inside ``_locked`` on a freshly loaded, non-retired project; the caller saves the
        project. Results derived from the old model are discarded, an active qualification
        conversation is paused and, with ``revise``, the lifecycle is revised with changed
        semantics (earlier verification no longer applies)."""
        alternate = {H.PNML: H.PETRI_NET_TEXT, H.PETRI_NET_TEXT: H.PNML}.get(filename)
        current = self.handoff.load(project.id, filename)
        if H.normalized(current) == H.normalized(content) and not (
                alternate and self.handoff.load(project.id, alternate) is not None):
            return False
        self.handoff.save(project.id, filename, content)
        if alternate:
            self.handoff.discard(project.id, alternate)
        self.handoff.invalidate_after_edit(project.id, filename)
        ref = conversation_ref(project)
        if ref and ref.status == 'active':
            ref.status = 'paused'
            set_conversation_ref(project, ref)
        if revise and self.machine.can(project.state, 'reviseDescription'):
            self._apply(project, intent, 'reviseDescription', semantics_changed=True,
                        summary=summary or (f'Imported {filename}' if current is None else f'Replaced {filename}'))
        return True
