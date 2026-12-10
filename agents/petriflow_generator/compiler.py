"""BPMN 2.0 XML -> Petriflow model.

Every flow node becomes one transition, with a place in front of it:

* all flows into a node end in that one place, so alternative branches merge there; only a parallel
  gateway that joins has a place per flow, and so waits for all of them;
* a decision (exclusive gateway with several outgoing flows) is a form on which a person chooses the
  branch. The arcs to the branches have a field as their weight, which the choice sets to 1 or 0;
* lanes become roles. Nobody could perform a task without a lane, so those get the role "Staff".
  A decision without a lane belongs to whoever did the step before it;
* start, end, parallel gateways and merges run automatically.

What cannot be translated faithfully is an error (:class:`BpmnConversionError`), never left out.
Same input, same output; ids are kept where Petriflow allows them.
"""
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field

from lxml import etree

from .model import Arc, DataField, Model, Place, Role, Transition
from .schemas import Finding, Severity

BPMN = "http://www.omg.org/spec/BPMN/20100524/MODEL"
_DI = "{http://www.omg.org/spec/BPMN/20100524/DI}"
_DC = "{http://www.omg.org/spec/DD/20100524/DC}"
_DD = "{http://www.omg.org/spec/DD/20100524/DI}"

STAFF = "Staff"            # role for what is in no lane
_NO_ACTOR = "Unassigned"   # the lane that text_to_bpmn's layout makes for nodes without an actor

_TASKS = {"task", "userTask", "serviceTask", "manualTask", "scriptTask", "businessRuleTask", "sendTask", "receiveTask"}
_GATEWAYS = {"exclusiveGateway", "parallelGateway"}
_EVENTS = {"startEvent", "endEvent", "intermediateThrowEvent"}
_TRIGGERS = {"messageEventDefinition", "timerEventDefinition", "signalEventDefinition", "conditionalEventDefinition",
             "escalationEventDefinition", "errorEventDefinition"}
# Nothing that steers the flow.
_NEUTRAL = {"definitions", "process", "collaboration", "participant", "laneSet", "lane", "childLaneSet", "flowNodeRef",
            "sequenceFlow", "conditionExpression", "incoming", "outgoing", "documentation", "extensionElements",
            "textAnnotation", "text", "association", "dataObject", "dataObjectReference", "dataStoreReference",
            "dataStore", "dataInputAssociation", "dataOutputAssociation", "sourceRef", "targetRef", "property",
            "ioSpecification", "dataInput", "dataOutput", "inputSet", "outputSet", "dataInputRefs", "dataOutputRefs",
            "group", "category", "categoryValue", "itemDefinition", "signal", "message", "error", "escalation",
            "resource", "potentialOwner", "performer", "humanPerformer", "resourceAssignmentExpression", "expression",
            "formalExpression", "script", "timeDuration", "timeDate", "timeCycle", "condition", "partitionElement"}
_SUPPORTED = _TASKS | _GATEWAYS | _EVENTS | _TRIGGERS | _NEUTRAL | {"subProcess"}

_RESERVED = set("""abstract as assert boolean break byte case catch char class const continue def default do double else
enum extends final finally float for goto if implements import in instanceof int interface long native new null package
private protected public return short static strictfp super switch synchronized this throw throws trait transient true
false try void volatile while""".split())

# Drawing: BPMN's coordinates, spread out because a net has about twice as many nodes.
_SCALE_X, _SCALE_Y, _GAP, _MARGIN = 1.5, 1.0, 75, 60


class BpmnConversionError(ValueError):
    """The BPMN cannot be converted faithfully; ``findings`` say why."""

    def __init__(self, findings: list[Finding]):
        super().__init__("; ".join(f.message for f in findings))
        self.findings = findings


@dataclass
class _Node:
    id: str
    kind: str
    name: str
    lane: str = ""
    into: list["_Flow"] = field(default_factory=list)
    out: list["_Flow"] = field(default_factory=list)
    at: tuple[int, int] = (0, 0)

    @property
    def decides(self) -> bool:
        return self.kind == "exclusiveGateway" and len(self.out) > 1

    @property
    def auto(self) -> bool:
        return self.kind in _EVENTS | _GATEWAYS and not self.decides

    @property
    def label(self) -> str:
        if self.name:
            return self.name
        if self.kind == "exclusiveGateway":
            return "Decision" if self.decides else "Merge"
        if self.kind == "parallelGateway":
            return "Parallel start" if len(self.out) > 1 else "Parallel end"
        return {"startEvent": "Start", "endEvent": "End", "intermediateThrowEvent": "Event"}.get(self.kind, "Unnamed task")


@dataclass
class _Flow:
    id: str
    source: str
    target: str
    name: str
    condition: bool
    points: list[tuple[int, int]] = field(default_factory=list)


def _error(code: str, message: str, ids=()) -> Finding:
    return Finding(severity=Severity.error, code=code, message=message, element_ids=list(ids))


def _warning(code: str, message: str, ids=()) -> Finding:
    return Finding(severity=Severity.warning, code=code, message=message, element_ids=list(ids))


def _info(code: str, message: str, ids=()) -> Finding:
    return Finding(severity=Severity.info, code=code, message=message, element_ids=list(ids))


def _text(value: str | None) -> str:
    return " ".join((value or "").split())


def _ref(value: str | None) -> str:
    """An id that may be given as a qualified name."""
    return (value or "").strip().rsplit(":", 1)[-1]


def _quoted(nodes) -> str:
    return ", ".join(f"“{n.label}”" for n in nodes)


# --- reading BPMN ----------------------------------------------------------------------------
def _parse(xml: str) -> etree._Element:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, remove_comments=True,
                             remove_pis=True)
    try:
        root = etree.fromstring(xml.encode("utf-8"), parser)
    except etree.XMLSyntaxError as exc:
        raise BpmnConversionError([_error("malformed_xml", f"The BPMN is not well-formed XML (line {exc.lineno}).")]) from None
    if root.getroottree().docinfo.doctype:
        raise BpmnConversionError([_error("dtd_not_allowed", "DOCTYPE declarations are not allowed in BPMN.")])
    if root.tag != f"{{{BPMN}}}definitions":
        raise BpmnConversionError([_error("not_bpmn", "The XML is not a BPMN 2.0 model.")])
    return root


def _local(el: etree._Element) -> str:
    return etree.QName(el).localname


def _read(root: etree._Element) -> tuple[str, str, dict[str, _Node], list[Finding]]:
    """The process' id and name, its nodes (with their flows), and findings that are not errors."""
    errors, findings = [], []
    unsupported: dict[str, list[str]] = {}
    for el in root.iter(f"{{{BPMN}}}*"):
        if _local(el) not in _SUPPORTED:
            owner = el if el.get("id") else el.getparent()
            unsupported.setdefault(_local(el), []).append(owner.get("id", "?"))
    for tag, ids in sorted(unsupported.items()):
        errors.append(_error("unsupported_bpmn_element", f"BPMN element <{tag}> is not supported in Petriflow models yet.", ids))
    if errors:  # they would be reported again, as flows that lead nowhere
        raise BpmnConversionError(errors)

    processes = [p for p in root.iter(f"{{{BPMN}}}process")
                 if any(_local(c) in _TASKS | _GATEWAYS | _EVENTS | {"subProcess"} for c in p.iterchildren(f"{{{BPMN}}}*"))]
    if len(processes) != 1:
        raise BpmnConversionError([_error("not_one_process", f"The BPMN must contain one process; it has {len(processes)}.")])
    process = processes[0]

    nodes: dict[str, _Node] = {}
    flows: list[_Flow] = []
    empty: list[_Node] = []
    for el in process.iterchildren(f"{{{BPMN}}}*"):
        tag, el_id = _local(el), el.get("id") or ""
        if tag == "sequenceFlow":
            condition = _text(el.findtext(f"{{{BPMN}}}conditionExpression"))
            flows.append(_Flow(el_id or f"flow{len(flows) + 1}", _ref(el.get("sourceRef")), _ref(el.get("targetRef")),
                               condition or _text(el.get("name")), bool(condition)))
        elif tag in _TASKS | _GATEWAYS | _EVENTS | {"subProcess"}:
            if not el_id or el_id in nodes:
                errors.append(_error("bad_id", f"A <{tag}> has no id of its own.", [el_id]))
                continue
            nodes[el_id] = _Node(el_id, tag, _text(el.get("name")))
            if tag == "subProcess":
                if el.get("triggeredByEvent") in ("true", "1") or any(
                        _local(c) not in {"incoming", "outgoing", "documentation", "extensionElements", "laneSet"}
                        for c in el.iterchildren(f"{{{BPMN}}}*")):
                    errors.append(_error("subprocess_content", f"The sub-process “{nodes[el_id].label}” has steps of its own; "
                                         "only empty ones can be converted yet.", [el_id]))
                else:
                    empty.append(nodes[el_id])
            if any(_local(c) in _TRIGGERS for c in el):
                findings.append(_info("event_trigger_ignored", f"What triggers the event “{nodes[el_id].label}” is not modelled.", [el_id]))

    if empty:
        findings.append(_info("empty_subprocess", f"Sub-processes without steps of their own are treated as tasks: {_quoted(empty)}.",
                              [n.id for n in empty]))

    for lane in root.iter(f"{{{BPMN}}}lane"):  # an inner lane comes after the one around it
        name = _text(lane.get("name"))
        for member in lane.iterchildren(f"{{{BPMN}}}flowNodeRef"):
            if _ref(member.text) in nodes:
                nodes[_ref(member.text)].lane = "" if name == _NO_ACTOR else name

    for f in flows:
        if f.source not in nodes or f.target not in nodes:
            errors.append(_error("dangling_flow", f"The flow {f.id!r} does not connect two steps of the process.", [f.id]))
            continue
        nodes[f.source].out.append(f)
        nodes[f.target].into.append(f)

    starts = [n for n in nodes.values() if n.kind == "startEvent"]
    if len(starts) != 1:
        errors.append(_error("not_one_start", f"The process must have one start event; it has {len(starts)}.", [n.id for n in starts]))
    for n in nodes.values():
        if n.kind == "startEvent" and n.into:
            errors.append(_error("flow_into_start", f"A flow goes into the start event “{n.label}”.", [n.id]))
        if n.kind == "endEvent" and n.out:
            errors.append(_error("flow_out_of_end", f"A flow leaves the end event “{n.label}”.", [n.id]))
        if n.kind != "startEvent" and not n.into:
            findings.append(_warning("no_incoming_flow", f"Nothing leads to “{n.label}”, so it never starts.", [n.id]))
        if n.kind != "endEvent" and not n.out:
            findings.append(_warning("no_outgoing_flow", f"Nothing follows “{n.label}”; the process ends there.", [n.id]))
        if n.kind not in _GATEWAYS:
            if len(n.out) > 1 and any(f.condition for f in n.out):
                errors.append(_error("conditional_flows", f"“{n.label}” has several outgoing flows with conditions; use a gateway.", [n.id]))
            elif len(n.out) > 1:
                findings.append(_warning("implicit_parallel", f"“{n.label}” has several outgoing flows without a gateway: they all start, in parallel.", [n.id]))
            if len(n.into) > 1:
                findings.append(_info("implicit_merge", f"Several flows go into “{n.label}” without a gateway: it starts for each of them.", [n.id]))
    if errors:
        raise BpmnConversionError(errors)

    _place(root, nodes, flows)
    name = _text(process.get("name")) or next((_text(p.get("name")) for p in root.iter(f"{{{BPMN}}}participant") if p.get("name")), "")
    return process.get("id") or "process", name, nodes, findings


def _place(root: etree._Element, nodes: dict[str, _Node], flows: list[_Flow]) -> None:
    """Positions of the nodes, from the BPMN drawing, and the corners of the flows."""
    drawn = set()
    for shape in root.iter(_DI + "BPMNShape"):
        n, box = nodes.get(_ref(shape.get("bpmnElement"))), shape.find(_DC + "Bounds")
        if n is not None and box is not None:
            x, y, w, h = (float(box.get(k) or 0) for k in ("x", "y", "width", "height"))
            n.at = (round((x + w / 2) * _SCALE_X), round((y + h / 2) * _SCALE_Y))
            drawn.add(n.id)
    if drawn == set(nodes):
        corners = {_ref(e.get("bpmnElement")): [(round(float(p.get("x")) * _SCALE_X), round(float(p.get("y")) * _SCALE_Y))
                                                for p in e.iter(_DD + "waypoint")][1:-1] for e in root.iter(_DI + "BPMNEdge")}
        for f in flows:
            f.points = corners.get(f.id, [])
        return
    # Not (completely) drawn: in columns by the distance from the start.
    column: dict[str, int] = {}
    todo = deque((n.id, 0) for n in nodes.values() if not n.into)
    while todo:
        node, depth = todo.popleft()
        if node not in column:
            column[node] = depth
            todo.extend((f.target, depth + 1) for f in nodes[node].out)
    rows: dict[int, int] = {}
    for n in nodes.values():
        c = column.get(n.id, 0)
        n.at = (c * 240, rows.get(c, 0) * 120)
        rows[c] = rows.get(c, 0) + 1


# --- building Petriflow ----------------------------------------------------------------------
class _Ids:
    """Unique ids that are valid Java identifiers, as Petriflow's actions need."""

    def __init__(self):
        self._used: set[str] = set()

    def __call__(self, raw: str) -> str:
        base = re.sub(r"[^A-Za-z0-9_]", "_", raw) or "x"
        if base[0].isdigit() or base in _RESERVED:
            base = "n_" + base
        name, n = base, 1
        while name in self._used:
            n += 1
            name = f"{base}_{n}"
        self._used.add(name)
        return name


def _performer(node: _Node, nodes: dict[str, _Node]) -> str:
    """The lane of a step; for a decision without one, that of the nearest step before it."""
    if node.lane or not node.decides:
        return node.lane
    seen, todo = {node.id}, deque([node])
    while todo:
        for f in todo.popleft().into:
            before = nodes[f.source]
            if before.id in seen:
                continue
            seen.add(before.id)
            if before.lane and not before.auto:
                return before.lane
            if before.kind in _GATEWAYS:
                todo.append(before)
    return ""


def compile_bpmn(xml: str, *, name: str = "") -> tuple[Model, list[Finding]]:
    """The model and what the user should know about it. ``BpmnConversionError`` if it cannot be made."""
    process_id, process_name, nodes, findings = _read(_parse(xml))
    ids = _Ids()
    transition_id = {n.id: ids(n.id) for n in nodes.values()}
    title = _text(name) or process_name or "Process"
    model = Model(id=re.sub(r"[^a-z0-9_]+", "_", process_id.lower()).strip("_") or "process", title=title)

    roles: dict[str, Role] = {}
    staff: list[_Node] = []
    for n in nodes.values():
        t = Transition(transition_id[n.id], *n.at, n.label, auto=n.auto)
        if not n.auto:
            who = _performer(n, nodes)
            if not who:
                staff.append(n)
                who = STAFF
            if who not in roles:
                roles[who] = Role(ids(f"role_{who}"), who)
            t.roles = [roles[who].id]
        model.transitions.append(t)
    model.roles = list(roles.values())
    if staff:
        findings.append(_warning("no_performer", f"No lane says who does {_quoted(staff)}; everybody with the role “{STAFF}” may.",
                                 [transition_id[n.id] for n in staff]))

    def arc(source: str, target: str, **more) -> None:
        model.arcs.append(Arc(ids(f"arc_{len(model.arcs) + 1}"), source, target, **more))

    def place(raw: str, x: int, y: int, tokens: int = 0) -> str:
        while any(abs(x - o.x) < 45 and abs(y - o.y) < 45 for o in (*model.transitions, *model.places)):
            y += 50
        model.places.append(Place(ids(raw), x, y, tokens))
        return model.places[-1].id

    entry: dict[str, str] = {}  # flow -> the place that it fills (flows may lack a unique id: by object)
    for n in nodes.values():
        x, y = n.at
        joins = n.kind == "parallelGateway" and len(n.into) > 1
        for i, flows in enumerate([[f] for f in n.into] if joins else [n.into]):
            p = place(f"p_{flows[0].id}" if joins else f"p_{n.id}", x - _GAP,
                      y + round((i - (len(n.into) - 1) / 2) * 60) if joins else y, int(n.kind == "startEvent"))
            arc(p, transition_id[n.id])
            for f in flows:
                entry[id(f)] = p
        if not n.out:
            arc(transition_id[n.id], place(f"end_{n.id}", x + _GAP, y))

    at = {p.id: p for p in model.places}
    for n, t in zip(nodes.values(), model.transitions):
        weights: dict[str, str] = {}
        for f in n.out:
            goal, reference = at[entry[id(f)]], ""
            if n.decides:
                reference = ids(f"go_{f.id}")
                weights[reference] = f.name or nodes[f.target].label
            # The flow's corners, as long as they lie before the place: beyond it there is the transition.
            points = [(x, y) for x, y in f.points
                      if not (x > goal.x - 20 and abs(y - nodes[f.target].at[1]) < 45 or abs(x - t.x) < 25 and abs(y - t.y) < 25)]
            arc(t.id, goal.id, weight=0 if reference else 1, reference=reference, points=points)
        if weights:
            t.choice = ids(f"choose_{n.id}")
            t.fields = [t.choice]
            model.fields.append(DataField(t.choice, "enumeration_map", n.label, weights))
            model.fields += [DataField(w, "number", f"Branch: {label}", init="0") for w, label in weights.items()]

    # Coordinates must not be negative.
    everything = [*model.transitions, *model.places]
    dx = _MARGIN - min([o.x for o in everything] + [x for a in model.arcs for x, _ in a.points])
    dy = _MARGIN - min([o.y for o in everything] + [y for a in model.arcs for _, y in a.points])
    for o in everything:
        o.x, o.y = o.x + dx, o.y + dy
    for a in model.arcs:
        a.points = [(x + dx, y + dy) for x, y in a.points]
    return model, findings
