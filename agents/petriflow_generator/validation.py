"""Can a model run from its start to its end, whatever is chosen on the way?

:func:`check_soundness` explores the reachable states. It treats a decision as a free choice between
its branches. It checks the flow only: whether a person has a role, or an action is correct, it cannot say.
"""
from __future__ import annotations

import time
from collections import deque

from .model import Model, Transition
from .schemas import Finding, Severity

_MAX_FINDINGS = 5


def _finding(severity: str, code: str, message: str, ids=()) -> Finding:
    return Finding(severity=Severity(severity), code=code, message=message, element_ids=list(ids))


def check_soundness(model: Model, *, max_states: int, timeout_s: float) -> tuple[str, str, list[Finding]]:
    """``(verdict, detail, findings)``; the verdict is ``passed``, ``failed`` or ``not_checked``."""
    index = {p.id: i for i, p in enumerate(model.places)}
    options = {t.id: model.options(t) for t in model.transitions}
    odd = [a for a in model.arcs if a.kind != "regular" or a.reference and a.reference not in options.get(a.source, {})]
    if odd:
        return "not_checked", "The model has arcs whose effect depends on data, or special arcs.", []

    takes: dict[str, dict[int, int]] = {t.id: {} for t in model.transitions}
    gives: dict[str, list[tuple[str, dict[int, int]]]] = {}  # per branch: (label, tokens)
    for a in model.arcs:
        if a.target in takes:
            takes[a.target][index[a.source]] = takes[a.target].get(index[a.source], 0) + a.weight
    for t in model.transitions:
        gives[t.id] = []
        for key, label in (options[t.id] or {"": ""}).items():
            tokens: dict[int, int] = {}
            for a in model.arcs:
                if a.source == t.id and a.reference in ("", key):
                    tokens[index[a.target]] = tokens.get(index[a.target], 0) + (1 if a.reference else a.weight)
            gives[t.id].append((label, tokens))
    used = {a.source for a in model.arcs}
    filled = {a.target for a in model.arcs}
    ends = {index[p.id] for p in model.places if p.id not in used and p.id in filled}

    start = tuple(p.tokens for p in model.places)
    if not any(start):
        return "failed", "No place holds a token, so nothing can start.", []
    if not ends:
        return "failed", "The model has no end.", []

    def is_final(m: tuple[int, ...]) -> bool:
        return all(not n or i in ends for i, n in enumerate(m))

    parent: dict[tuple[int, ...], tuple[tuple[int, ...], str] | None] = {start: None}
    into: dict[tuple[int, ...], list[tuple[int, ...]]] = {start: []}
    todo, fired, dead = deque([start]), set(), []
    complete, unbounded = True, None
    deadline = time.monotonic() + timeout_s
    while todo and not unbounded:
        if len(parent) > max_states or time.monotonic() > deadline:
            complete = False
            break
        m = todo.popleft()
        stuck = True
        for t in model.transitions:
            if not all(m[i] >= n for i, n in takes[t.id].items()):
                continue
            stuck = False
            fired.add(t.id)
            for label, tokens in gives[t.id]:
                new = list(m)
                for i, n in takes[t.id].items():
                    new[i] -= n
                for i, n in tokens.items():
                    new[i] += n
                new = tuple(new)
                if new in parent:
                    into[new].append(m)
                    continue
                parent[new], into[new] = (m, f"{t.label}: {label}" if label else t.label), [m]
                todo.append(new)
                before = m
                while before is not None and unbounded is None:  # more tokens than a state on the way here had
                    if all(x >= y for x, y in zip(new, before)):
                        unbounded = new
                    before = parent[before][0] if parent[before] else None
        if stuck and not is_final(m):
            dead.append(m)

    def way(m) -> str:
        steps = []
        while parent[m]:
            m, step = parent[m]
            steps.append(step)
        steps.reverse()
        return " → ".join(steps if len(steps) <= 8 else [*steps[:3], "…", *steps[-4:]])

    findings: list[Finding] = []
    if unbounded:
        grown = [model.places[i].id for i, n in enumerate(unbounded) if n > 1]
        before = _feeders(model, grown[0]) if grown else ""
        findings.append(_finding("error", "unbounded", "A loop starts ever more work" + (f": after {before}" if before else "")
                                 + f". One way there: {way(unbounded)}.", grown))
        return "failed", "A loop starts ever more work, so the process may never end.", findings

    findings += _explain_deadlocks(model, takes, dead, way)
    if complete:
        can_end, todo = set(), deque(m for m in parent if is_final(m))
        can_end.update(todo)
        while todo:
            for before in into[todo.popleft()]:
                if before not in can_end:
                    can_end.add(before)
                    todo.append(before)
        doomed = set(dead)  # what leads only to the deadlocks that are reported already
        todo = deque(dead)
        while todo:
            for before in into[todo.popleft()]:
                if before not in doomed:
                    doomed.add(before)
                    todo.append(before)
        endless = [m for m in parent if m not in can_end and m not in doomed]
        if endless:
            findings.append(_finding("error", "endless_loop", f"The process can get into a loop that it never leaves. One way there: {way(endless[0])}."))
        never = [t for t in model.transitions if t.id not in fired]
        if never:
            findings.append(_finding("error", "never_runs", "Can never run: " + ", ".join(f"“{t.label}”" for t in never) + ".", [t.id for t in never]))
        if any(is_final(m) and sum(m) > 1 for m in parent):
            findings.append(_finding("info", "several_ends", "One run can reach several ends, or one end more than once."))
    states = f"{len(parent)} states"
    if any(f.severity is Severity.error for f in findings):
        what = {"deadlock": "the process can get stuck", "endless_loop": "it can loop forever", "never_runs": "some steps never run"}
        said = list(dict.fromkeys(what[f.code] for f in findings if f.code in what))
        return "failed", f"{'; '.join(said).capitalize()} ({states} explored{'' if complete else ', not all'}).", findings
    if not complete:
        return "not_checked", f"Too many states to explore all of them ({states}).", findings
    return "passed", f"Every run can reach an end ({states} explored).", findings


def _feeders(model: Model, place: str) -> str:
    """The steps that fill a place."""
    label = {t.id: t.label for t in model.transitions}
    names = list(dict.fromkeys(label[a.source] for a in model.arcs if a.target == place))
    return " or ".join(f"“{n}”" for n in names) or "nothing"


def _explain_deadlocks(model: Model, takes: dict, dead: list, way) -> list[Finding]:
    """Which step waits for what, once per step."""
    findings: dict[tuple, Finding] = {}
    for m in dead:
        waiting: list[tuple[Transition, list[int]]] = []
        for t in model.transitions:
            missing = [i for i, n in takes[t.id].items() if m[i] < n]
            if len(missing) < len(takes[t.id]):
                waiting.append((t, missing))
        for t, missing in waiting:
            has = [i for i in takes[t.id] if i not in missing]
            key = (t.id, tuple(missing))
            if key not in findings:
                findings[key] = _finding(
                    "error", "deadlock",
                    f"The process gets stuck at “{t.label}”, which waits for all of its incoming flows: "
                    f"{' and '.join(_feeders(model, model.places[i].id) for i in has)} arrived, but "
                    f"{' and '.join(_feeders(model, model.places[i].id) for i in missing)} will not. "
                    f"One way there: {way(m)}.", [t.id])
        if not waiting and not findings:
            findings[("",)] = _finding("error", "deadlock", f"The process gets stuck. One way there: {way(m)}.")
    found = list(findings.values())
    if len(found) > _MAX_FINDINGS:
        found[_MAX_FINDINGS:] = [_finding("info", "more_deadlocks", f"{len(found) - _MAX_FINDINGS} more ways to get stuck.")]
    return found
