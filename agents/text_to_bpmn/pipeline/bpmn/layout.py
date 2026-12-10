"""Deterministic diagram-interchange (DI) layout.

Produces bounds for every node, plus optional pool/lane bands, and the waypoints of every flow.
The aim is a compact diagram:

- Nodes are placed left-to-right in columns by their longest path from a start. Loops do not count:
  a flow that leads back to an earlier node would otherwise push the nodes of the loop apart.
- Columns are only as wide as their nodes, and a side input stands right before the node it leads to.
- When the process has actors, each node is placed in its actor's lane. Lanes are as high as needed,
  ordered to keep connected nodes close, and left out when the actor has no nodes.
- Flows run horizontally and vertically through the gaps between columns and rows, not across nodes.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .model import BpmnGraph, GATEWAY_KINDS, START, END, INTERMEDIATE

# Node sizes by kind.
_EVENT_KINDS = {START, END, INTERMEDIATE}
_TASK_W, _TASK_H = 100, 80
_GW = 50
_EV = 36

_COL_GAP = 60          # between columns; vertical parts of flows run here
_LABEL_W = 80          # least column width: events and gateways have their name underneath
_ROW_H = 120           # leaves 40 between tasks; horizontal parts of flows run here
_LANE_PAD = 10
_POOL_X, _POOL_Y = 160, 80
_LANE_HEADER = 30
_UNASSIGNED = "Unassigned"
_TRACKS = (30, 18, 42, 24, 36, 12, 48)  # positions of parallel flows within a column gap
_BEND_COST = 30
_OVERLAP_COST = 5      # per pixel that two flows share, so they can be told apart


@dataclass
class Rect:
    x: int
    y: int
    width: int
    height: int


@dataclass
class Geometry:
    nodes: dict[str, Rect] = field(default_factory=dict)
    edges: dict[str, list[tuple[int, int]]] = field(default_factory=dict)
    lanes: list[tuple[str, Rect]] = field(default_factory=list)  # (lane name, bounds)
    lane_members: dict[str, list[str]] = field(default_factory=dict)
    pool: Rect | None = None


def _size(kind: str) -> tuple[int, int]:
    if kind in _EVENT_KINDS:
        return _EV, _EV
    if kind in GATEWAY_KINDS:
        return _GW, _GW
    return _TASK_W, _TASK_H


def _forward_flows(graph: BpmnGraph) -> list[tuple[str, str]]:
    """The flows as (source, target), without those that close a loop."""
    succ: dict[str, list[str]] = {n.id: [] for n in graph.nodes}
    has_input = set()
    for f in graph.flows:
        if f.source in succ and f.target in succ and f.source != f.target:
            succ[f.source].append(f.target)
            has_input.add(f.target)

    # Depth-first from the beginnings of the process; a flow to a node on the current path loops.
    order = ([n.id for n in graph.nodes if n.id not in has_input]
             + [n.id for n in graph.nodes if n.kind == START] + [n.id for n in graph.nodes])
    forward: list[tuple[str, str]] = []
    done: set[str] = set()
    for root in order:
        if root in done:
            continue
        path = {root}
        stack = [(root, iter(succ[root]))]
        while stack:
            node, rest = stack[-1]
            target = next(rest, None)
            if target is None:
                stack.pop()
                path.discard(node)
                done.add(node)
            elif target not in path:
                forward.append((node, target))
                if target not in done:
                    path.add(target)
                    stack.append((target, iter(succ[target])))
    return forward


def _ranks(graph: BpmnGraph) -> dict[str, int]:
    """The column of every node."""
    succ: dict[str, list[str]] = {n.id: [] for n in graph.nodes}
    pred: dict[str, list[str]] = {n.id: [] for n in graph.nodes}
    for source, target in _forward_flows(graph):
        succ[source].append(target)
        pred[target].append(source)

    # Topological order, and with it the longest path to each node.
    rank = {n.id: 0 for n in graph.nodes}
    waiting = {nid: len(sources) for nid, sources in pred.items()}
    order = [nid for nid, count in waiting.items() if count == 0]
    for nid in order:  # grows while iterating
        for target in succ[nid]:
            rank[target] = max(rank[target], rank[nid] + 1)
            waiting[target] -= 1
            if waiting[target] == 0:
                order.append(target)

    # Shorten flows within the same width: first move nodes right, towards what they lead to, then
    # back left unless that makes more flows longer than it makes shorter.
    for nid in reversed(order):
        if succ[nid] and len(succ[nid]) >= len(pred[nid]):
            rank[nid] = min(rank[t] for t in succ[nid]) - 1
    for nid in order:
        if pred[nid] and len(pred[nid]) >= len(succ[nid]):
            rank[nid] = max(rank[p] for p in pred[nid]) + 1
    return rank


def _lane_order(heights: dict[str, int], flows: list[tuple[str, str]]) -> list[str]:
    """The lanes rearranged, starting from the given order, so that flows between them are short."""
    lanes = list(heights)

    def cost(order: list[str]) -> float:
        middle, y = {}, 0
        for name in order:
            middle[name] = y + heights[name] / 2
            y += heights[name]
        return sum(abs(middle[a] - middle[b]) for a, b in flows)

    best, best_cost = lanes, cost(lanes)
    improved = True
    while improved:
        improved = False
        for name in lanes:
            others = [x for x in best if x != name]
            for i in range(len(lanes)):
                candidate = others[:i] + [name] + others[i:]
                candidate_cost = cost(candidate)
                if candidate_cost < best_cost:
                    best, best_cost, improved = candidate, candidate_cost, True
    return best


class _Router:
    """Chooses waypoints: short, with few bends, not through nodes or on top of other flows."""

    def __init__(self, gaps: list[int], channels: list[int], nodes: dict[str, Rect]):
        self.gaps = gaps          # gaps[i]: x of the gap before column i (and one after the last)
        self.channels = channels  # y of the horizontal gaps between rows
        self.nodes = nodes
        self._used: list[tuple[str, str, tuple[int, int], tuple[int, int]]] = []

    def route(self, source: str, target: str, source_col: int, target_col: int) -> list[tuple[int, int]]:
        s, t = self.nodes[source], self.nodes[target]
        start = (s.x + s.width, s.y + s.height // 2)
        end = (t.x, t.y + t.height // 2)
        paths = []
        if start[1] == end[1] and end[0] > start[0]:
            paths.append([start, end])
        out_xs = [self.gaps[source_col + 1] + x for x in _TRACKS]
        in_xs = [self.gaps[target_col] + x for x in _TRACKS]
        if target_col > source_col:
            for x in dict.fromkeys(out_xs + in_xs):
                paths.append([start, (x, start[1]), (x, end[1]), end])
        if target_col != source_col + 1:
            for y in self.channels:
                for x1 in out_xs:
                    for x2 in in_xs:
                        paths.append([start, (x1, start[1]), (x1, y), (x2, y), (x2, end[1]), end])
        best, best_cost = paths[0], float("inf")
        for path in sorted(paths, key=_base_cost):
            if _base_cost(path) >= best_cost:
                break  # the rest cannot be better
            cost = _base_cost(path) + self._conflict_cost(path, source, target)
            if cost < best_cost:
                best, best_cost = path, cost
        self._used += [(source, target, a, b) for a, b in zip(best, best[1:])]
        # Drop zero-length parts (source and target in the same row).
        return [p for i, p in enumerate(best) if i == 0 or p != best[i - 1]]

    def _conflict_cost(self, path: list[tuple[int, int]], source: str, target: str) -> int:
        cost = 0
        for a, b in zip(path, path[1:]):
            for nid, r in self.nodes.items():
                if (nid not in (source, target) and min(a[0], b[0]) < r.x + r.width and max(a[0], b[0]) > r.x
                        and min(a[1], b[1]) < r.y + r.height and max(a[1], b[1]) > r.y):
                    cost += 10_000
            for other_source, other_target, c, d in self._used:
                # Flows with the same beginning or end may share that part of their way.
                if other_source != source and other_target != target:
                    cost += _OVERLAP_COST * _shared_length(a, b, c, d)
        return cost


def _base_cost(path: list[tuple[int, int]]) -> int:
    return _BEND_COST * len(path) + sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for a, b in zip(path, path[1:]))


def _shared_length(a, b, c, d) -> int:
    for fixed, along in ((0, 1), (1, 0)):
        if a[fixed] == b[fixed] == c[fixed] == d[fixed]:
            return max(0, min(max(a[along], b[along]), max(c[along], d[along]))
                       - max(min(a[along], b[along]), min(c[along], d[along])))
    return 0


def layout(graph: BpmnGraph) -> Geometry:
    geo = Geometry()
    rank = _ranks(graph)
    columns = max(rank.values(), default=0) + 1

    # Lanes: the actors that have nodes, plus one for nodes without a recognised actor.
    lane_of = {n.id: n.lane if n.lane in graph.lanes else _UNASSIGNED for n in graph.nodes}
    lanes = [name for name in dict.fromkeys([*graph.lanes, _UNASSIGNED]) if name in lane_of.values()]

    # Columns.
    width = [_LABEL_W] * columns
    for node in graph.nodes:
        width[rank[node.id]] = max(width[rank[node.id]], _size(node.kind)[0])
    gaps = [_POOL_X + _LANE_HEADER]
    for w in width:
        gaps.append(gaps[-1] + _COL_GAP + w)

    # Rows: in its lane a node takes the row of a node that leads to it, or the nearest free one.
    row: dict[str, int] = {}
    taken: set[tuple[str, int, int]] = set()
    for node in sorted(graph.nodes, key=lambda n: rank[n.id]):
        lane, col = lane_of[node.id], rank[node.id]
        wanted = next((row[f.source] for f in graph.flows
                       if f.target == node.id and f.source in row and lane_of[f.source] == lane), 0)
        candidates = sorted(range(len(graph.nodes)), key=lambda r: (abs(r - wanted), r))
        row[node.id] = next(r for r in candidates if (lane, col, r) not in taken)
        taken.add((lane, col, row[node.id]))

    rows = {name: 1 + max(row[nid] for nid in lane_of if lane_of[nid] == name) for name in lanes}
    heights = {name: rows[name] * _ROW_H + 2 * _LANE_PAD for name in lanes}
    lanes = _lane_order(heights, [(lane_of[f.source], lane_of[f.target]) for f in graph.flows
                                  if f.source in lane_of and f.target in lane_of])

    lane_top: dict[str, int] = {}
    channels: list[int] = []
    y = _POOL_Y
    for name in lanes:
        lane_top[name] = y + _LANE_PAD
        for r in range(rows[name] + 1):
            channels += [lane_top[name] + r * _ROW_H + offset for offset in (0, -8, 8)]
        geo.lanes.append((name, Rect(x=_POOL_X + _LANE_HEADER, y=y, width=0, height=heights[name])))
        y += heights[name]

    for node in graph.nodes:
        w, h = _size(node.kind)
        col = rank[node.id]
        geo.nodes[node.id] = Rect(
            x=gaps[col] + _COL_GAP + (width[col] - w) // 2,
            y=lane_top[lane_of[node.id]] + row[node.id] * _ROW_H + (_ROW_H - h) // 2,
            width=w, height=h,
        )

    pool_width = gaps[-1] + _COL_GAP - _POOL_X
    if graph.lanes:
        for _, rect in geo.lanes:
            rect.width = pool_width - _LANE_HEADER
        for name in lanes:
            geo.lane_members[name] = [n.id for n in graph.flow_nodes() if lane_of[n.id] == name]
        geo.pool = Rect(x=_POOL_X, y=_POOL_Y, width=pool_width, height=y - _POOL_Y)
    else:
        geo.lanes = []

    # Short flows first: they have the fewest ways to go.
    router = _Router(gaps, channels, geo.nodes)
    flows = [f for f in graph.flows if f.source in geo.nodes and f.target in geo.nodes]
    for f in sorted(flows, key=lambda f: abs(rank[f.target] - rank[f.source])):
        geo.edges[f.id] = router.route(f.source, f.target, rank[f.source], rank[f.target])

    return geo
