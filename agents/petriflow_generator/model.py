"""A Petriflow model, and how it is written to and read from Petriflow XML.

Covers what the generator makes: roles, choice forms, transitions, places and arcs. :func:`read_xml`
also reads models of other tools; whatever else is in them is left out of the result.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from lxml import etree

SCHEMA = Path(__file__).resolve().parent / "schema" / "petriflow.schema.xsd"


class InvalidPetriflow(ValueError):
    """The XML is not a Petriflow model."""


@dataclass
class Role:
    id: str
    title: str


@dataclass
class DataField:
    id: str
    type: str
    title: str
    options: dict[str, str] = field(default_factory=dict)  # key -> label
    init: str = ""


@dataclass
class Transition:
    id: str
    x: int
    y: int
    label: str
    auto: bool = False
    roles: list[str] = field(default_factory=list)
    fields: list[str] = field(default_factory=list)  # on its form
    # The field that chooses one branch: its option keys are the fields that weigh the outgoing arcs.
    choice: str = ""


@dataclass
class Place:
    id: str
    x: int
    y: int
    tokens: int = 0
    label: str = ""


@dataclass
class Arc:
    id: str
    source: str
    target: str
    weight: int = 1
    reference: str = ""    # field (or place) that gives the weight
    kind: str = "regular"
    points: list[tuple[int, int]] = field(default_factory=list)


@dataclass
class Model:
    id: str
    title: str
    roles: list[Role] = field(default_factory=list)
    fields: list[DataField] = field(default_factory=list)
    transitions: list[Transition] = field(default_factory=list)
    places: list[Place] = field(default_factory=list)
    arcs: list[Arc] = field(default_factory=list)

    def role_titles(self, t: Transition) -> list[str]:
        title = {r.id: r.title for r in self.roles}
        return [title.get(r, r) for r in t.roles]

    def options(self, t: Transition) -> dict[str, str]:
        """The branches that can be chosen at ``t``: weight field -> label."""
        return next((f.options for f in self.fields if f.id == t.choice), {}) if t.choice else {}

    def describe(self) -> dict:
        """What the demo shows next to the drawing."""
        title = {f.id: f.title for f in self.fields}
        return {
            "title": self.title,
            "roles": [r.title for r in self.roles],
            "transitions": [{"id": t.id, "label": t.label, "auto": t.auto, "roles": self.role_titles(t),
                             "fields": [title.get(f) or f for f in t.fields],
                             "options": [{"key": k, "label": v} for k, v in self.options(t).items()]}
                            for t in self.transitions],
            "arcs": [{"id": a.id, "label": label} for t in self.transitions
                     for key, label in self.options(t).items()
                     for a in self.arcs if a.source == t.id and a.reference == key],
            "summary": self.summary(),
        }

    def summary(self) -> dict:
        return {"transitions": len(self.transitions), "automatic_transitions": sum(t.auto for t in self.transitions),
                "decisions": sum(bool(t.choice) for t in self.transitions), "places": len(self.places),
                "arcs": len(self.arcs), "roles": [r.title for r in self.roles]}


# --- writing ---------------------------------------------------------------------------------
def _initials(title: str) -> str:
    words = re.findall(r"[A-Z0-9]+", title.upper())
    return ("".join(w[0] for w in words) if len(words) >= 3 else "".join(words)).ljust(3, "X")[:3]


def _xml_text(text: object) -> str:
    """Without the control characters that XML does not allow."""
    return re.sub(r"[^\t\n\r\x20-퟿-�\U00010000-\U0010ffff]", "", str(text))


def _choice_action(choice: str, keys: list[str]) -> str:
    """Weight 1 for the chosen branch, 0 for the others. Built from ids only: labels are the author's text."""
    head = ", ".join(f"{i}: f.{i}" for i in (choice, *keys))
    return "\n".join([f"{head};"] + [f'change {k} value {{ {choice}.value == "{k}" ? 1 : 0 }}' for k in keys])


def to_xml(model: Model) -> str:
    def add(parent, tag: str, value: object = None, **attributes):
        el = etree.SubElement(parent, tag, **attributes)
        if value is not None:
            el.text = _xml_text(value)
        return el

    doc = etree.Element("document")
    for tag, value in (("id", model.id), ("version", "1.0.0"), ("initials", _initials(model.title)), ("title", model.title),
                       # Off: a task without a role must not be open to everybody.
                       ("defaultRole", "false"), ("anonymousRole", "false"), ("transitionRole", "false")):
        add(doc, tag, value)
    for r in model.roles:
        el = add(doc, "role")
        add(el, "id", r.id)
        add(el, "title", r.title)
    for f in model.fields:
        el = add(doc, "data", type=f.type)
        add(el, "id", f.id)
        add(el, "title", f.title)
        if f.options:
            options = add(el, "options")
            for key, label in f.options.items():
                add(options, "option", label, key=key)
        if f.init:
            add(el, "init", f.init)
    for t in model.transitions:
        el = add(doc, "transition")
        for tag in ("id", "x", "y", "label"):
            add(el, tag, getattr(t, tag))
        if t.auto:
            add(el, "priority", 1)
            add(el, "trigger", type="auto")
        for role in t.roles:
            ref = add(el, "roleRef")
            add(ref, "id", role)
            add(add(ref, "logic"), "perform", "true")
        if t.fields:
            group = add(el, "dataGroup")
            for tag, value in (("id", f"form_{t.id}"), ("cols", 2), ("rows", len(t.fields)), ("layout", "grid")):
                add(group, tag, value)
            for row, name in enumerate(t.fields):
                ref = add(group, "dataRef")
                add(ref, "id", name)
                logic = add(ref, "logic")
                add(logic, "behavior", "editable")
                add(logic, "behavior", "required")
                layout = add(ref, "layout")
                for tag, value in (("x", 0), ("y", row), ("rows", 1), ("cols", 2), ("template", "material"),
                                   ("appearance", "outline")):
                    add(layout, tag, value)
        if t.choice:
            # Before finishing: that is when the tokens go to the branches.
            event = add(el, "event", type="finish")
            add(event, "id", f"finish_{t.id}")
            action = add(add(event, "actions", phase="pre"), "action", id=f"choose_branch_{t.id}")
            action.text = etree.CDATA(_choice_action(t.choice, list(model.options(t))))
    for p in model.places:
        el = add(doc, "place")
        for tag in ("id", "x", "y", "label", "tokens"):
            add(el, tag, getattr(p, tag))
        add(el, "static", "false")
    for a in model.arcs:
        el = add(doc, "arc")
        for tag, value in (("id", a.id), ("type", a.kind), ("sourceId", a.source), ("destinationId", a.target),
                           ("multiplicity", a.weight)):
            add(el, tag, value)
        if a.reference:
            add(el, "reference", a.reference)
        for x, y in a.points:
            point = add(el, "breakpoint")
            add(point, "x", x)
            add(point, "y", y)
    return etree.tostring(doc, pretty_print=True, xml_declaration=True, encoding="UTF-8").decode("utf-8")


# --- reading ---------------------------------------------------------------------------------
@lru_cache(maxsize=1)
def _schema() -> etree.XMLSchema:
    return etree.XMLSchema(etree.parse(str(SCHEMA)))


def _parse(xml: str) -> etree._Element:
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, remove_comments=True,
                             remove_pis=True)
    try:
        root = etree.fromstring(xml.encode("utf-8"), parser)
    except etree.XMLSyntaxError as exc:
        raise InvalidPetriflow(f"Not well-formed XML: {exc}") from None
    if root.getroottree().docinfo.doctype:
        raise InvalidPetriflow("XML with a DOCTYPE is not accepted.")
    if root.tag != "document":
        raise InvalidPetriflow("Not a Petriflow model: the root element must be <document>.")
    return root


def schema_errors(xml: str) -> list[str]:
    """Why the XML does not conform to the Petriflow schema; empty if it does."""
    schema, root = _schema(), _parse(xml)
    return [] if schema.validate(root) else [f"line {e.line}: {e.message}" for e in schema.error_log]


def read_xml(xml: str) -> Model:
    """A model that conforms to the schema."""
    root = _parse(xml)
    errors = schema_errors(xml)
    if errors:
        raise InvalidPetriflow("It does not conform to the Petriflow schema: " + "; ".join(errors[:5]))

    def text(el, tag: str) -> str:
        return (el.findtext(tag) or "").strip()

    def number(el, tag: str) -> int:
        return int(text(el, tag) or 0)

    model = Model(text(root, "id"), text(root, "title"))
    model.roles = [Role(text(r, "id"), text(r, "title") or text(r, "name")) for r in root.findall("role")]
    for d in root.findall("data"):
        options = {o.get("key"): (o.text or "").strip() for o in d.findall("options/option")}
        model.fields.append(DataField(text(d, "id"), d.get("type"), text(d, "title"), options, text(d, "init")))
    model.places = [Place(text(p, "id"), number(p, "x"), number(p, "y"), number(p, "tokens"), text(p, "label"))
                    for p in root.findall("place")]
    for a in root.findall("arc"):
        points = [(number(b, "x"), number(b, "y")) for b in a.findall("breakpoint")]
        model.arcs.append(Arc(text(a, "id"), text(a, "sourceId"), text(a, "destinationId"), number(a, "multiplicity"),
                              text(a, "reference"), text(a, "type"), points))
    by_id = {f.id: f for f in model.fields}
    for t in root.findall("transition"):
        tr = Transition(text(t, "id"), number(t, "x"), number(t, "y"), text(t, "label"),
                        auto=any(g.get("type") == "auto" for g in t.findall("trigger")),
                        roles=[text(r, "id") for r in t.findall("roleRef") if text(r, "logic/perform") in ("true", "1")],
                        fields=[text(d, "id") for d in (*t.findall("dataRef"), *t.findall("dataGroup/dataRef"))])
        weights = {a.reference for a in model.arcs if a.source == tr.id and a.reference}
        tr.choice = next((i for i in tr.fields if i in by_id and by_id[i].type == "enumeration_map"
                          and weights and set(by_id[i].options) == weights), "")
        model.transitions.append(tr)
    return model
