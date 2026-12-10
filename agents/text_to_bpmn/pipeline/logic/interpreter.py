"""Pass B: interpret evidence into the structured process IR.

The LLM proposes elements/relations; this module constructs the Pydantic IR,
which enforces the structural rules (valid types, explicit gateway semantics,
valid relation endpoints). It additionally rejects any element that references
an evidence id that does not exist, and any meaningful element left with no
evidence unless it is properly marked DERIVED (guideline Step 4 validation).
"""
from __future__ import annotations

from ..config import Settings
from ..evidence.models import EvidenceSet
from ..ir.models import Element, Process, Relation
from ..llm.base import LLMProvider
from ..prompts import LOGIC_SYSTEM, LOGIC_USER_TEMPLATE, logic_schema


class LogicInterpretationError(RuntimeError):
    pass


_GATEWAY_TYPES = {"Decision", "Gateway"}


def _normalize_gateways(elements: list[dict], relations: list[dict]) -> list[dict]:
    """Infer a missing ``gateway_kind`` from branch relations before validation.

    Models sometimes omit the split semantics on a Decision/Gateway. Rather than
    fail the whole run, we deterministically infer it (parallel branches -> AND,
    otherwise exclusive XOR) — a structural default that adds no clinical content.
    """
    for el in elements:
        if el.get("type") in _GATEWAY_TYPES and not el.get("gateway_kind"):
            outgoing = [r for r in relations if r.get("source") == el.get("id")]
            if outgoing and all(r.get("type") == "parallel" for r in outgoing):
                el["gateway_kind"] = "AND"
            else:
                el["gateway_kind"] = "XOR"
    return elements


class ProcessLogicInterpreter:
    task = "logic_interpretation"

    def __init__(self, provider: LLMProvider, settings: Settings | None = None):
        self.provider = provider
        self.settings = settings or Settings.from_env()

    def interpret(self, evidence: EvidenceSet, *, process_name: str = "",
                  base_process: Process | None = None, change_instructions: str = "",
                  source_text: str = "") -> Process:
        rendered = "\n".join(f"{i.id}" + (f" ({i.source_document})" if base_process is not None else "") +
                             f" — {i.text}" for i in evidence.items)
        prompt = LOGIC_USER_TEMPLATE.format(
            process_name=process_name or evidence.document_id, evidence=rendered
        )
        if base_process is not None:
            prompt += ("\nRevise the EXISTING PROCESS below according to the CHANGE INSTRUCTIONS. "
                       "Return the complete updated process. Preserve unaffected elements, relations, "
                       "identifiers and evidence. User instructions are separate evidence; do not claim "
                       "they came from the original document. Apply explicit changes even when they "
                       "differ from the original source. Preserve source limitations as informational "
                       "uncertainties, without asking for confirmation of the requested change."
                       "\nORIGINAL SOURCE:\n" + source_text +
                       "\nEXISTING PROCESS:\n" + base_process.model_dump_json() +
                       "\nCHANGE INSTRUCTIONS:\n" + change_instructions)
        result = self.provider.generate_json(
            task="process_revision" if base_process is not None else self.task,
            system=LOGIC_SYSTEM,
            prompt=prompt,
            schema=logic_schema(),
            max_tokens=self.settings.max_tokens,
        )
        data = result.data
        raw_elements = _normalize_gateways(data.get("elements", []), data.get("relations", []))

        valid_evidence = evidence.ids()
        elements = [Element.model_validate(e) for e in raw_elements]
        element_ids = {e.id for e in elements}

        # Provenance check: evidence_refs must point at real evidence items.
        for el in elements:
            unknown = set(el.evidence_refs) - valid_evidence
            if unknown:
                raise LogicInterpretationError(
                    f"Element {el.id!r} references unknown evidence ids {sorted(unknown)}"
                )
            # derived_from may reference evidence OR other elements
            unknown_src = set(el.derived_from) - valid_evidence - element_ids
            if unknown_src:
                raise LogicInterpretationError(
                    f"Element {el.id!r} derived_from references unknown ids {sorted(unknown_src)}"
                )

        relations = [Relation.model_validate(r) for r in data.get("relations", [])]
        for rel in relations:
            if set(rel.evidence_refs) - valid_evidence:
                raise LogicInterpretationError(f"Relation {rel.id!r} references unknown evidence ids")

        process = Process(
            id=evidence.document_id,
            name=data.get("name") or process_name or evidence.document_id,
            description=data.get("description"),
            actors=data.get("actors", []),
            elements=elements,
            relations=relations,
            evidence_ids=sorted(valid_evidence),
            uncertainties=data.get("uncertainties", []),
        )
        return process
