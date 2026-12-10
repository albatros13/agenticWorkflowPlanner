"""Store a PNML net that the user uploads next to the generated ones."""
from __future__ import annotations

import json
from pathlib import Path

from agents.runs import new_run_id

from .demo.view import build_view, parse_pnml


def store_pnml(pnml: str, runs_dir: Path, *, name: str = "") -> str:
    """Check and store the net as it is; returns its reference. ``PnmlError`` if it is not a net.

    ``response.json`` has the fields of a generated net's response that describe a net."""
    view = build_view(parse_pnml(pnml), analyze=True)
    ref = new_run_id()
    soundness = view["soundness"]
    response = {
        "status": "succeeded", "input_type": "pnml", "process_name": name.strip() or "Uploaded net",
        "net_summary": view["summary"],
        "initial_marking": view["initial_marking"], "final_marking": view["final_marking"],
        "validation": {"soundness": soundness["verdict"], "soundness_detail": soundness["detail"],
                       "findings": view["findings"]},
        "pnml_ref": ref,
    }
    run = runs_dir / ref
    run.mkdir(parents=True)
    (run / "response.json").write_text(json.dumps(response, indent=2), encoding="utf-8")
    # The net last: a folder is a saved net once it has one.
    (run / "net.pnml").write_text(pnml, encoding="utf-8")
    return ref
