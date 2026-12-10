"""Pass B: interpret evidence into the structured process IR.

The LLM proposes elements/relations; this module constructs the Pydantic IR,
which enforces the structural rules (valid types, explicit gateway semantics,
valid relation endpoints). What the LLM got wrong is repaired first, and noted in
the process's ``warnings`` (see :mod:`.repair`). Only a change of a process is refused if
steps or connections would be lost. An evidence id that does not exist is
removed, and a meaningful element without evidence is marked AMBIGUOUS, unless it is
properly marked DERIVED (guideline Step 4 validation).
"""
from __future__ import annotations

from ..config import Settings
from ..evidence.models import EvidenceSet
from ..ir.models import Process
from ..llm.base import LLMProvider
from ..prompts import LOGIC_SYSTEM, LOGIC_USER_TEMPLATE, logic_schema
from .repair import Warnings, _text, records, repair_elements, repair_relations, texts


class LogicInterpretationError(RuntimeError):
    pass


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
                       "\nEXISTING PROCESS:\n" + base_process.model_dump_json(exclude={"warnings"}) +
                       "\nCHANGE INSTRUCTIONS:\n" + change_instructions)
        result = self.provider.generate_json(
            task="process_revision" if base_process is not None else self.task,
            system=LOGIC_SYSTEM,
            prompt=prompt,
            schema=logic_schema(),
            max_tokens=self.settings.max_tokens,
        )
        data = result.data if isinstance(result.data, dict) else {}
        warnings = Warnings()
        valid_evidence = evidence.ids()
        raw_elements, raw_relations = (records(data, key, warnings) for key in ("elements", "relations"))
        elements = repair_elements(raw_elements, raw_relations, valid_evidence, warnings)
        if not elements:
            raise LogicInterpretationError("The LLM found no process steps in the text.")
        relations = repair_relations(raw_relations, elements, valid_evidence, warnings)
        if base_process is not None and warnings.lost:  # rather keep the model there is
            raise LogicInterpretationError("; ".join(warnings.lost))

        process = Process(
            id=evidence.document_id,
            name=_text(data.get("name")) or process_name or evidence.document_id,
            description=_text(data.get("description")) or None,
            actors=texts(data.get("actors")),
            elements=elements,
            relations=relations,
            evidence_ids=sorted(valid_evidence),
            uncertainties=texts(data.get("uncertainties")),
            warnings=warnings.texts(),
        )
        return process
