"""Make what the LLM returned fit the process IR, and say what was wrong with it.

The IR models are strict. An LLM does not always keep to its schema, and one wrong field should not cost
the user the whole diagram. So a mistake is corrected where it is clear what was meant; otherwise
the wrong part gets a neutral value or is left out, with a warning. What is not supported by evidence is
never made to look as if it were: it gets the status AMBIGUOUS.
"""
from __future__ import annotations

import json
import re
from enum import Enum

from pydantic import ValidationError

from ..ir.enums import GATEWAY_TYPES, MEANINGFUL_TYPES, ElementType, GatewayKind, RelationType, Uncertainty
from ..ir.models import Element, Relation, TemporalConstraint, Threshold

# What else LLMs call things: looked for, in this order, in the letters of the value.
_ELEMENT_WORDS = (("gateway", ElementType.GATEWAY), ("decision", ElementType.DECISION),
                  ("subprocess", ElementType.SUBPROCESS), ("start", ElementType.START),
                  ("task", ElementType.ACTIVITY), ("activity", ElementType.ACTIVITY), ("step", ElementType.ACTIVITY),
                  ("endevent", ElementType.END), ("data", ElementType.DATA_OBJECT),
                  ("message", ElementType.MESSAGE), ("event", ElementType.EVENT))
_RELATION_WORDS = (("condition", RelationType.CONDITIONAL), ("sequence", RelationType.SEQUENCE),
                   ("parallel", RelationType.PARALLEL), ("message", RelationType.MESSAGE), ("data", RelationType.DATA))
_GATEWAY_WORDS = (("exclusive", GatewayKind.XOR), ("parallel", GatewayKind.AND), ("inclusive", GatewayKind.OR))
_SHOWN = 3  # examples in a warning


class Warnings:
    """Warnings by kind, so that the same mistake in many places gives one."""

    def __init__(self):
        self._found: dict[str, list[str]] = {}
        self.lost: list[str] = []  # the warnings about steps and connections that are missing or uncertain

    def add(self, message: str, where: str = "", *, lost: bool = False) -> None:
        if lost:
            self.lost.append(f"{message}: {where}" if where else message)
        places = self._found.setdefault(message, [])
        if where and where not in places:
            places.append(where)

    def texts(self) -> list[str]:
        texts = []
        for message, places in self._found.items():
            more = f" and {len(places) - _SHOWN} more" if len(places) > _SHOWN else ""
            texts.append(message + (f": {', '.join(places[:_SHOWN])}{more}" if places else "") + ".")
        return texts


def _letters(value) -> str:
    return re.sub(r"[^a-z]", "", value.lower()) if isinstance(value, str) else ""


def _member(kinds: type[Enum], value, words=()):
    """The member of ``kinds`` that ``value`` means, or None."""
    letters = _letters(value)
    if not letters:
        return None
    return (next((k for k in kinds if _letters(k.value) == letters), None)
            or next((k for word, k in words if word in letters), None))


def _printable(value):
    """``value`` without the characters that XML does not allow."""
    if isinstance(value, str):
        return re.sub("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", value)
    if isinstance(value, list):
        return [_printable(v) for v in value]
    return {k: _printable(v) for k, v in value.items()} if isinstance(value, dict) else value


def _text(value) -> str:
    """``value`` if it is a text or a number, as text."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return ""
    return _printable(str(value)).strip()


def texts(value) -> list[str]:
    """``value`` as a list of texts: an LLM may return just the one text."""
    items = value if isinstance(value, list) else [value]
    return list(dict.fromkeys(t for t in map(_text, items) if t))


def records(data: dict, key: str, warnings: Warnings) -> list[dict]:
    """The objects in the list ``data[key]``."""
    value = data.get(key) if isinstance(data, dict) else None
    if isinstance(value, str):  # JSON in a text
        try:
            value = json.loads(value)
        except ValueError:
            pass
    if isinstance(value, dict):
        value = list(value.values()) if all(isinstance(v, dict) for v in value.values()) else [value]
    if not isinstance(value, list):
        if value is not None:
            warnings.add(f"The {key} in the LLM's answer could not be read", lost=True)
        return []
    if not all(isinstance(v, dict) for v in value):
        warnings.add(f"Some of the {key} in the LLM's answer could not be read and were left out", lost=True)
    return [_printable(v) for v in value if isinstance(v, dict)]


def _xml_id(value: str) -> str:
    from ..bpmn.model import _ncname  # noqa: PLC0415 - what the compiler makes of the id

    return _ncname(value)


def _free_id(wanted: str, taken: set[str]) -> str:
    """``wanted``, with a number if it is taken; also takes it. Ids must differ in the diagram too."""
    new, n = wanted, 1
    while _xml_id(new) in taken:
        n += 1
        new = f"{wanted}_{n}"
    taken.add(_xml_id(new))
    return new


def _validated(model, data: dict, where: str, warnings: Warnings):
    """``model`` from ``data``. A field that still is not valid is left out; None if that is not enough."""
    fields = {k: v for k, v in data.items() if k in model.model_fields and v is not None}
    for _ in range(len(fields) + 1):
        try:
            return model.model_validate(fields)
        except ValidationError as exc:
            wrong = {e["loc"][0] for e in exc.errors() if e["loc"]} & fields.keys()
            if not wrong:
                return None
            for name in sorted(wrong):
                del fields[name]
                warnings.add(f"The LLM gave an invalid {name.replace('_', ' ')}, which was ignored", where)
    return None


def _parts(model, value, what: str, where: str, warnings: Warnings) -> list:
    """The valid ones of a list of thresholds or temporal constraints."""
    good = []
    for item in value if isinstance(value, list) else [value] if value else []:
        try:
            good.append(model.model_validate(item))
        except ValidationError:
            shown = " ".join(_text(v) for v in item.values()) if isinstance(item, dict) else _text(item)
            warnings.add(f"A {what} could not be read and is not in the model", f"{where} ({shown.strip() or 'empty'})")
    return good


def _status(raw: dict, where: str, warnings: Warnings) -> Uncertainty:
    value = raw.get("status")
    if value is None:
        return Uncertainty.EXPLICIT
    status = _member(Uncertainty, value)
    if status is None:
        warnings.add(f"The LLM gave the unknown status “{value}”, taken as AMBIGUOUS", where)
    return status or Uncertainty.AMBIGUOUS


def repair_elements(raw_elements: list[dict], raw_relations: list[dict], evidence: set[str],
                    warnings: Warnings) -> list[Element]:
    elements, taken = [], set()
    raw_ids = {_text(raw.get("id")) for raw in raw_elements}
    for number, raw in enumerate(raw_elements, 1):
        given = _text(raw.get("id"))
        name = _text(raw.get("name")) or _text(raw.get("description"))
        where = f"“{name or given or f'element {number}'}”"

        type_ = _member(ElementType, raw.get("type"), _ELEMENT_WORDS)
        if type_ is None:
            warnings.add(f"The LLM gave the unknown type “{raw.get('type')}”, taken for an activity", where)
            type_ = ElementType.ACTIVITY
        id_ = _free_id(given or f"element_{number}", taken)
        if given and id_ != given:
            warnings.add("Several elements had the same id; their connections may be wrong", where, lost=True)
        if not name and type_ not in (ElementType.START, ElementType.END, ElementType.GATEWAY):
            warnings.add("An element had no name", id_)

        kind = raw.get("gateway_kind")
        if type_ in GATEWAY_TYPES:
            gateway = _member(GatewayKind, kind, _GATEWAY_WORDS) or _member(GatewayKind, raw.get("type"), _GATEWAY_WORDS)
            if gateway is None:
                # Not stated: parallel branches -> AND, otherwise XOR. A structural default, which adds no content.
                types = [_member(RelationType, r.get("type"), _RELATION_WORDS) for r in raw_relations
                         if _text(r.get("source")) == given]
                gateway = GatewayKind.AND if types and set(types) == {RelationType.PARALLEL} else GatewayKind.XOR
                if kind:
                    warnings.add(f"The LLM gave the unknown gateway kind “{kind}”; check the gateway", where)
        else:
            gateway = None
            if kind:
                warnings.add(f"The LLM made an {type_.value.lower()} a gateway too; it is drawn without that"
                             if type_.value[0] in "AE" else
                             f"The LLM made a {type_.value.lower()} a gateway too; it is drawn without that", where)

        refs, sources = texts(raw.get("evidence_refs")), texts(raw.get("derived_from"))
        known = [r for r in refs if r in evidence]
        derived = [s for s in sources if s in evidence or s in raw_ids]
        if len(known) < len(refs) or len(derived) < len(sources):
            warnings.add("The LLM referred to statements that are not in the source text", where)
        status = _status(raw, where, warnings)
        supported = known or status in (Uncertainty.MISSING, Uncertainty.AMBIGUOUS) or (
            status is Uncertainty.DERIVED and derived)
        if type_ in MEANINGFUL_TYPES and not supported:
            status = Uncertainty.AMBIGUOUS
            warnings.add("Not supported by the source text; check whether it belongs in the model", where)

        element = _validated(Element, {
            **raw, "id": id_, "type": type_, "name": name or (type_.value if type_ is not ElementType.GATEWAY else ""),
            "gateway_kind": gateway, "status": status, "evidence_refs": known, "derived_from": derived,
            "description": _text(raw.get("description")) or None, "actor": _text(raw.get("actor")) or None,
            **{key: texts(raw.get(key)) for key in ("inputs", "outputs", "conditions")},
            "confidence": _confidence(raw.get("confidence")),
            "thresholds": _parts(Threshold, raw.get("thresholds"), "threshold", where, warnings),
            "temporal_constraints": _parts(TemporalConstraint, raw.get("temporal_constraints"), "time limit", where, warnings),
        }, where, warnings)
        if element is None:
            warnings.add("The LLM described an element wrongly; it was left out", where, lost=True)
        else:
            elements.append(element)
    return elements


def _confidence(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 1.0
    return number if 0 <= number <= 1 else 1.0


def repair_relations(raw_relations: list[dict], elements: list[Element], evidence: set[str],
                     warnings: Warnings) -> list[Relation]:
    by_id = {e.id: e for e in elements}
    relations, taken = [], {_xml_id(e.id) for e in elements}

    def find(value) -> Element | None:
        """The element that is meant: by its id, else by what only one is called."""
        text = _text(value)
        if text in by_id:
            return by_id[text]
        same = [e for e in elements if text and text.lower() in (e.id.lower(), e.name.lower())]
        return same[0] if len(same) == 1 else None

    for number, raw in enumerate(raw_relations, 1):
        ends = [find(raw.get("source")), find(raw.get("target"))]
        source, target = (f"“{e.name or e.id}”" if e else f"“{_text(raw.get(end)) or '?'}” (unknown)"
                          for e, end in zip(ends, ("source", "target")))
        where = f"{source} → {target}"
        if None in ends:
            warnings.add("A connection to an unknown element was left out", where, lost=True)
            continue

        condition = _text(raw.get("condition")) or None
        type_ = _member(RelationType, raw.get("type"), _RELATION_WORDS)
        misplaced = _member(RelationType, raw.get("status"))  # seen: "status": "SEQUENCE"
        if type_ is None and misplaced is not None:
            type_ = misplaced
        if type_ is None:
            type_ = RelationType.CONDITIONAL if condition else RelationType.SEQUENCE
            warnings.add(f"The LLM gave the unknown connection type “{raw.get('type')}”, taken as {type_.value}", where)
        if type_ is RelationType.CONDITIONAL and not condition:
            type_ = RelationType.SEQUENCE
            warnings.add("A condition is missing", where)

        refs = texts(raw.get("evidence_refs"))
        known = [r for r in refs if r in evidence]
        if len(known) < len(refs):
            warnings.add("The LLM referred to statements that are not in the source text", where)
        relation = _validated(Relation, {
            **raw, "id": _free_id(_text(raw.get("id")) or f"flow_{number}", taken), "type": type_,
            "source": ends[0].id, "target": ends[1].id, "condition": condition, "evidence_refs": known,
            "status": _status(raw, where, warnings)}, where, warnings)
        if relation is None:
            warnings.add("The LLM described a connection wrongly; it was left out", where, lost=True)
        else:
            relations.append(relation)
    return relations
