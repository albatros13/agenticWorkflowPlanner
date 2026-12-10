"""BPMN models that the user uploads: check one, and store it as a run like the generated ones.

Such a run has no source text, evidence or IR, only the BPMN; its metadata says ``source: upload``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

from agents.runs import new_run_id

from .compare import read_bpmn
from .pipeline.bpmn.namespaces import BPMN, BPMNDI
from .pipeline.pipeline.artifacts import ArtifactStore
from .runs import bpmn_resources, runs_dir
from .shaping import build_validation

_UTF8 = ("utf-8", "us-ascii", "ascii")


@dataclass
class CheckedBpmn:
    """``errors``: why the model cannot be used. ``warnings``: what the user should know."""
    xml: str = ""
    name: str = ""
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    validation: dict | None = None
    resources: dict | None = None


def check_bpmn(data: bytes, filename: str = "") -> CheckedBpmn:
    """A model must be valid BPMN 2.0 and have a drawing. A flow that is not connected well is a
    warning, as for generated models."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
    try:
        tree = etree.fromstring(data, parser).getroottree()
    except etree.XMLSyntaxError as exc:
        return CheckedBpmn(errors=[f"The file is not well-formed XML: {exc}"])
    root = tree.getroot()
    if tree.docinfo.doctype:
        return CheckedBpmn(errors=["XML with a DOCTYPE is not accepted."])
    if root.tag != f"{{{BPMN}}}definitions":
        return CheckedBpmn(errors=["The file is not a BPMN 2.0 model."])

    if (tree.docinfo.encoding or "utf-8").lower() in _UTF8:
        xml = data.decode("utf-8-sig")
    else:  # models are kept as UTF-8
        xml = '<?xml version="1.0" encoding="UTF-8"?>\n' + etree.tostring(root, encoding="unicode")

    checked = CheckedBpmn(xml=xml, name=_name(root, filename), validation=build_validation(xml, None),
                          resources=bpmn_resources(xml))
    if not checked.validation["bpmn_valid"]:
        # "<string>:3:0:ERROR:SCHEMASV:SCHEMAV_...: Element ..." -> "line 3: Element ..."
        checked.errors += ["It does not conform to the BPMN 2.0 schema:"] + [
            re.sub(r"^[^:]*:(\d+):\d+:[A-Z]+:\w+:\w+: ", r"line \1: ", e).replace(f"{{{BPMN}}}", "")
            for e in checked.validation["bpmn_errors"]]
    nodes = read_bpmn(xml).nodes
    drawn = {(el.get("bpmnElement") or "").rsplit(":", 1)[-1] for el in root.iter(f"{{{BPMNDI}}}BPMNShape")}
    missing = [n for n in nodes.values() if n.id not in drawn]
    if not nodes:
        checked.errors.append("The model has no events, activities or gateways.")
    elif len(missing) == len(nodes):
        checked.errors.append("The model has no drawing (BPMN DI). Open it in a BPMN editor, lay it out and save it again.")
    elif missing:
        checked.warnings.append("Not in the drawing: " + ", ".join(f"“{n.name or n.id}”" for n in missing[:5])
                                + (f" and {len(missing) - 5} more" if len(missing) > 5 else "") + ".")
    if not checked.validation["connectivity_ok"]:
        checked.warnings.append("The flow is not well connected: " + "; ".join(checked.validation["connectivity_errors"]) + ".")
    return checked


def _name(root: etree._Element, filename: str) -> str:
    for tag in ("participant", "process"):
        for el in root.iter(f"{{{BPMN}}}{tag}"):
            if (el.get("name") or "").strip():
                return " ".join(el.get("name").split())
    return re.sub(r"[_\s]+", " ", Path(filename).stem).strip()


def store_bpmn(checked: CheckedBpmn, *, name: str = "", filename: str = "", root: Path | None = None) -> str:
    """Store a checked model; returns the run id."""
    if checked.errors:
        raise ValueError(" ".join(checked.errors))
    run_id = new_run_id()
    store = ArtifactStore.new_run(root or runs_dir(), run_id)
    counts = checked.resources["counts"]
    store.save("document", {"source_document": filename, "text": ""})
    store.save("origin", {"name": name.strip() or checked.name})
    # The BPMN last: a folder is a stored run once it has one.
    store.save("bpmn", checked.xml, meta={"source": "upload", "n_nodes": counts["nodes"], "n_flows": counts["flows"]})
    return run_id
