"""Pass A: turn retrieved/ingested chunks into source-anchored evidence items.

The LLM only *selects and segments* statements; the extractor deterministically
copies each item's location from the cited chunk. Items that cite an unknown
chunk are left out, with a warning — this is what enforces "traceable to source" and blocks
answers from model memory (guideline Steps 2 & 4).
"""
from __future__ import annotations

from ..config import Settings
from ..ingestion.base import Document
from ..ingestion.chunker import Chunk
from ..llm.base import LLMProvider
from ..logic.repair import Warnings, _confidence, _free_id, _text, records
from ..pipeline.artifacts import ArtifactStore
from ..prompts import EVIDENCE_SYSTEM, EVIDENCE_USER_TEMPLATE, evidence_schema
from .models import EvidenceItem, EvidenceSet


class EvidenceExtractionError(RuntimeError):
    pass


class EvidenceExtractor:
    task = "evidence_extraction"

    def __init__(self, provider: LLMProvider, settings: Settings | None = None):
        self.provider = provider
        self.settings = settings or Settings.from_env()

    def extract(self, document: Document, chunks: list[Chunk]) -> EvidenceSet:
        by_id = {c.id: c for c in chunks}
        rendered = "\n\n".join(
            f"[{c.id}] (section: {c.section or 'n/a'})\n{c.text}" for c in chunks
        )
        prompt = EVIDENCE_USER_TEMPLATE.format(
            source_document=document.source_document, chunks=rendered
        )
        result = self.provider.generate_json(
            task=self.task,
            system=EVIDENCE_SYSTEM,
            prompt=prompt,
            schema=evidence_schema(),
            max_tokens=self.settings.max_tokens,
        )

        items: list[EvidenceItem] = []
        warnings, taken = Warnings(), set()
        for number, raw in enumerate(records(result.data, "items", warnings), 1):
            text = _text(raw.get("text"))
            if not text:
                warnings.add("Some statements in the LLM's answer had no text and were left out")
                continue
            chunk = by_id.get(_text(raw.get("source_chunk_id"))) or _quoted_in(text, chunks)
            if chunk is None:  # unanchored evidence is never accepted
                warnings.add("The LLM did not say where in the source these statements come from, so they were not used",
                             f"“{text[:80]}{'…' if len(text) > 80 else ''}”")
                continue
            items.append(
                EvidenceItem(
                    id=_free_id(_text(raw.get("id")) or f"E{number}", taken),
                    text=text,
                    source_document=document.source_document,
                    section=chunk.section,
                    page=chunk.location.page,
                    location=chunk.location,
                    source_chunk_id=chunk.id,
                    confidence=_confidence(raw.get("confidence")),
                )
            )
        if not items:
            raise EvidenceExtractionError(" ".join(["No evidence extracted from document.", *warnings.texts()]))
        return EvidenceSet(
            document_id=document.id,
            document_hash=ArtifactStore.content_hash(document.text),
            items=items,
            warnings=warnings.texts(),
        )


def _quoted_in(text: str, chunks: list[Chunk]) -> Chunk | None:
    """The chunk that has the statement word for word."""
    def plain(value: str) -> str:
        return " ".join(value.lower().split())

    return next((c for c in chunks if plain(text) in plain(c.text)), None)
