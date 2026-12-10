"""Compare two Petriflow models: which steps, connections and roles they share, and what differs.

Compared is the process: the transitions, who performs them, and which follows which under what
condition. Places, whose ids are generated, only show up as the connections that they make. Pairing
and comparison are those of BPMN models. No LLM is involved, except in :func:`explain_models`.
"""
from __future__ import annotations

from agents.text_to_bpmn import compare as bpmn
from agents.text_to_bpmn.pipeline.llm.base import LLMProvider

from .model import Model


def _process(model: Model) -> bpmn.Model:
    places = {p.id: p for p in model.places}
    into = {p: [a for a in model.arcs if a.target == p] for p in places}
    out = {p: [a for a in model.arcs if a.source == p] for p in places}
    nodes = {}
    for t in model.transitions:
        sources = [a.source for a in model.arcs if a.target == t.id]
        targets = [a.target for a in model.arcs if a.source == t.id]
        if t.choice:
            kind, group = "decision", "gateway"
        elif not t.auto:
            kind, group = "task", "activity"
        elif sources and not any(into[p] for p in sources):
            kind, group = "start", "start event"
        elif targets and not any(out[p] for p in targets):
            kind, group = "end", "end event"
        else:
            kind, group = "automatic step", "gateway"
        nodes[t.id] = bpmn.Node(t.id, kind, group, t.label, " / ".join(model.role_titles(t)))
    conditions = {(t.id, key): label for t in model.transitions for key, label in model.options(t).items()}
    flows = []
    for p in places:
        for a in into[p]:
            for b in out[p]:
                nodes[a.source].after.append(b.target)
                nodes[b.target].before.append(a.source)
                # Both arcs, so that the drawing can mark them.
                flows.append(bpmn.Flow(f"{a.id} {b.id}", a.source, b.target, conditions.get((a.source, a.reference), "")))
    return bpmn.Model(nodes, flows, list(dict.fromkeys(n.actor for n in nodes.values() if n.actor)))


def compare_petriflow(a: Model, b: Model) -> dict:
    """As :func:`agents.text_to_bpmn.compare.compare_models`; actors are roles."""
    return bpmn.compare_models(_process(a), _process(b))


def explain_models(provider: LLMProvider, a: Model, b: Model, *, name_a: str = "", name_b: str = "",
                   max_tokens: int = 4096) -> dict:
    """``{"summary", "differences": [{title, explanation, importance}]}`` in the LLM's words."""
    return bpmn.explain(provider, "petriflow_comparison", bpmn.EXPLAIN_SYSTEM.replace("BPMN process models", "Petriflow process models"),
                        bpmn._describe(compare_petriflow(a, b), name_a, name_b), max_tokens)
