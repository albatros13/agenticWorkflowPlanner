"""Lossless verbose traces and deterministic eFLINT scenario export."""
from __future__ import annotations

import re

from .schemas import ExecutionTrace, PropertyResult, TraceLabel

PREFIX = {"trigger": "", "create": "+", "terminate": "-", "obfuscate": "~"}


def source_label(label: TraceLabel) -> str:
    return PREFIX[label.operation] + label.target


def validate_trace(trace: ExecutionTrace) -> None:
    for model in (trace.physical, trace.normative):
        if model is not None and [s.state for s in model.states] != list(range(len(model.states))):
            raise ValueError("Nonconsecutive native states")
        if model is not None and not model.states:
            raise ValueError("Missing initialized state")
    if trace.normative is not None:
        if ([p for p, _ in trace.product] != list(range(len(trace.physical.states)))
                or any(n < 0 or n >= len(trace.normative.states) for _, n in trace.product)
                or any(b[1] < a[1] for a, b in zip(trace.product, trace.product[1:]))
                or trace.product[0] != (0, 0)):
            raise ValueError("Invalid product mapping")
    elif trace.product:
        raise ValueError("Product without normative trace")


def add_replay(trace: ExecutionTrace, inputs: dict) -> None:
    composed = trace.normative is not None
    model = inputs.get("normative" if composed else "physical", {})
    native = trace.normative if composed else trace.physical
    if model.get("language") != "eflint":
        trace.replay_unavailable = "No eFLINT model in this trace."
        return
    source = model.get("source", "")
    if not source or model.get("dependencies") or re.search(r"#\s*(?:require|include)\b", source):
        trace.replay_unavailable = "A single-file export requires a self-contained eFLINT specification."
        return
    lines = []
    for index, state in enumerate(native.states):
        statements = [source_label(label) + "." for label in state.labels]
        if not statements and index < len(native.states) - 1:
            trace.replay_unavailable = "This trace contains a step without a replayable input."
            return
        if len(statements) > 1:
            lines.append("{\n    " + "\n    ".join(statements) + "\n}")
        elif statements:
            lines.append(statements[0])
    # Decoded states start AFTER model initialization, but include the analysis start prefix.
    trace.replay_eflint = source + "\n\n" + "\n".join(lines) + "\n"


def property_result(raw: dict, inputs: dict | None = None) -> PropertyResult:
    prop = PropertyResult(id=str(raw.get("id", "?")), outcome=str(raw.get("outcome", "?")),
                          bound=raw.get("bound"), completion=raw.get("completion"))
    traces = raw.get("traces") or []
    if traces and isinstance(traces[0], dict):
        prop.witness = [list(s.get("actions", [])) for s in traces[0].get("steps", []) if isinstance(s, dict)]
    for raw_trace in traces:
        if not isinstance(raw_trace, dict) or "physical" not in raw_trace:
            continue  # Older / concise results retain their original witness.
        try:
            trace = ExecutionTrace.model_validate(raw_trace)
            validate_trace(trace)
            if prop.outcome == "counterexample":
                add_replay(trace, inputs or {})
            prop.traces.append(trace)
        except ValueError:
            # Do not change a checker verdict, or invent a partial diagram, on a bad trace.
            prop.traces = []
            prop.trace_error = "Detailed trace unavailable."
            break
    if prop.traces:
        prop.witness = [[source_label(label) for label in state.labels]
                        for state in prop.traces[0].physical.states if state.labels]
    return prop
