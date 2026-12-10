"""The diagram layout: compact, nothing on top of anything else, and flows around the nodes."""
import pytest

from agents.text_to_bpmn.pipeline.bpmn.layout import layout
from agents.text_to_bpmn.pipeline.bpmn.model import END, EXCLUSIVE, START, TASK, BFlow, BNode, BpmnGraph


def graph(nodes: str, flows: str) -> BpmnGraph:
    """nodes: "id:lane ..."; flows: "a>b ..."."""
    kinds = {"S": START, "E": END, "G": EXCLUSIVE}
    parsed = [n.split(":") for n in nodes.split()]
    lanes = dict.fromkeys(p[1] for p in parsed if len(p) > 1)
    return BpmnGraph("p", "P", [BNode(p[0], kinds.get(p[0][0], TASK), p[0], p[1] if len(p) > 1 else None)
                                for p in parsed],
                     [BFlow(f.replace(">", "_"), *f.split(">")) for f in flows.split()], lanes=list(lanes))


GRAPHS = {
    "loop": graph("S:a T1:a T2:b G:b T3:b E:a", "S>T1 T1>T2 T2>G G>T3 T3>T1 G>E"),
    "branches": graph("S:a G:a T1:a T2:a T3:a T4:a T5:b E:b", "S>G G>T1 G>T2 G>T3 G>T4 G>T5 T1>E T2>E T3>E T4>E T5>E"),
    "shortcut": graph("S G T1 T2 T3 E", "S>G G>T1 T1>T2 T2>T3 T3>E G>E"),
    "self-loop": graph("S T E", "S>T T>T T>E"),
    "only a loop": graph("T1 T2", "T1>T2 T2>T1"),
    "side input": graph("S T1 T2 T3 Z E", "S>T1 T1>T2 T2>T3 T3>E Z>E"),
    "nothing": graph("", ""),
}


def crosses(a, b, r):
    return (min(a[0], b[0]) < r.x + r.width and max(a[0], b[0]) > r.x
            and min(a[1], b[1]) < r.y + r.height and max(a[1], b[1]) > r.y)


@pytest.mark.parametrize("name", GRAPHS)
def test_nothing_overlaps(name):
    g = GRAPHS[name]
    geo = layout(g)
    rects = list(geo.nodes.values())
    for i, a in enumerate(rects):
        assert not any(crosses((b.x, b.y), (b.x + b.width, b.y + b.height), a) for b in rects[i + 1:])
    assert set(geo.edges) == {f.id for f in g.flows}
    for f in g.flows:
        points, s, t = geo.edges[f.id], geo.nodes[f.source], geo.nodes[f.target]
        assert points[0] == (s.x + s.width, s.y + s.height // 2) and points[-1] == (t.x, t.y + t.height // 2)
        for a, b in zip(points, points[1:]):
            assert a[0] == b[0] or a[1] == b[1]
            assert not any(crosses(a, b, r) for r in rects)
    for lane, rect in geo.lanes:
        for nid in geo.lane_members[lane]:
            n = geo.nodes[nid]
            assert rect.y <= n.y and n.y + n.height <= rect.y + rect.height
            assert rect.x <= n.x and n.x + n.width <= rect.x + rect.width


def test_a_loop_does_not_stretch_the_diagram():
    # Regression: each round of the loop pushed its nodes further right (a pool 26,830 wide).
    assert layout(GRAPHS["loop"]).pool.width < 6 * 170 + 100


def test_a_side_input_stands_next_to_its_target():
    nodes = layout(GRAPHS["side input"]).nodes
    assert nodes["Z"].x == nodes["T3"].x


def test_lanes_without_nodes_are_left_out_and_connected_lanes_are_neighbours():
    g = graph("S:a T1:b T2:c T3:a T4:c E:a", "S>T2 T2>T3 T3>T4 T4>E T1>T2")
    g.lanes.append("empty")
    names = [name for name, _ in layout(g).lanes]
    assert sorted(names) == ["a", "b", "c"] and names[1] == "c"
