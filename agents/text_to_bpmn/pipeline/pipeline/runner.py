"""Stage orchestration.

Each stage is independently callable and persists its artifact; each depends on
the previous via :meth:`ArtifactStore.require`, so a missing upstream artifact
raises instead of silently continuing (guideline Step 1).
"""
from __future__ import annotations

from pathlib import Path

from ..bpmn.compiler import BpmnCompiler, CompiledModel
from ..config import Settings
from ..evidence.extractor import EvidenceExtractor
from ..evidence.models import EvidenceItem, EvidenceSet
from ..ingestion.base import Document, DocumentLoader
from ..ingestion.chunker import Chunk, SemanticChunker
from ..ingestion.markdown_loader import MarkdownLoader
from ..ingestion.pdf_loader import PdfLoader
from ..ir.models import Process
from ..llm.base import LLMProvider
from ..logic.interpreter import ProcessLogicInterpreter
from .artifacts import ArtifactStore

_LOADERS: list[DocumentLoader] = [MarkdownLoader(), PdfLoader()]


class Pipeline:
    def __init__(
        self,
        provider: LLMProvider,
        *,
        store: ArtifactStore,
        settings: Settings | None = None,
    ):
        self.provider = provider
        self.store = store
        self.settings = settings or Settings.from_env()
        self._chunker = SemanticChunker()

    def _meta(self, extra: dict | None = None) -> dict:
        meta = {
            "provider": self.provider.name,
            "prompt_version": self.settings.prompt_version,
            "pipeline_version": self.settings.pipeline_version,
        }
        if extra:
            meta.update(extra)
        return meta

    # --- Stage 1: ingestion ----------------------------------------------------
    def ingest(self, path: Path) -> Document:
        path = Path(path)
        loader = next((ld for ld in _LOADERS if ld.can_load(path)), None)
        if loader is None:
            raise ValueError(f"No loader available for {path.suffix!r}")
        return self._ingest_document(loader.load(path))

    def ingest_text(self, text: str, *, source_document: str = "input.md", doc_id: str = "input") -> Document:
        """Ingest raw markdown/plain text (used by the API for pasted/uploaded text)."""
        document = MarkdownLoader().load_text(text, source_document=source_document, doc_id=doc_id)
        return self._ingest_document(document)

    def _ingest_document(self, document: Document) -> Document:
        self.store.save(
            "document", document,
            meta=self._meta({"document_hash": ArtifactStore.content_hash(document.text)}),
        )
        chunks = self._chunker.chunk(document)
        self.store.save("chunks", chunks, meta=self._meta({"n_chunks": len(chunks)}))
        return document

    # --- Stage 2: evidence (Pass A) -------------------------------------------
    def extract_evidence(self) -> EvidenceSet:
        document = Document.model_validate(self.store.require("document"))
        chunks = [Chunk.model_validate(c) for c in self.store.require("chunks")]
        evidence = EvidenceExtractor(self.provider, self.settings).extract(document, chunks)
        self.store.save("evidence", evidence, meta=self._meta({"n_items": len(evidence.items)}))
        return evidence

    # --- Stage 3: logic interpretation (Pass B) -------------------------------
    def interpret(self, *, process_name: str = "") -> Process:
        evidence = EvidenceSet.model_validate(self.store.require("evidence"))
        process = ProcessLogicInterpreter(self.provider, self.settings).interpret(
            evidence, process_name=process_name
        )
        process.warnings = evidence.warnings + process.warnings
        self.store.save("ir", process, meta=self._meta({"n_elements": len(process.elements)}))
        return process

    # --- Stage 3, for a change of a model --------------------------------------
    def revise(self, base: ArtifactStore, instructions: str) -> tuple[EvidenceSet, Process]:
        """Reuse a saved process and its evidence, recording the instruction as a new source."""
        document = base.require("document")
        process = Process.model_validate(base.require("ir"))
        evidence = EvidenceSet.model_validate(base.require("evidence"))
        evidence_id = "edit_" + self.store.run_dir.name
        evidence.items.append(EvidenceItem(id=evidence_id, text=instructions,
                                          source_document="user-instruction:" + self.store.run_dir.name))
        self.store.save("document", document)
        self.store.save("chunks", base.require("chunks"))
        self.store.save("evidence", evidence)
        self.store.save("revision", {"parent_run_id": base.run_dir.name, "instructions": instructions})
        revised = ProcessLogicInterpreter(self.provider, self.settings).interpret(
            evidence, process_name=process.name, base_process=process,
            change_instructions=instructions, source_text=document["text"])
        # Record which parts were changed by this instruction, independent of model citations.
        for old_items, new_items in ((process.elements, revised.elements), (process.relations, revised.relations)):
            old = {item.id: item for item in old_items}
            for item in new_items:
                if item != old.get(item.id) and evidence_id not in item.evidence_refs:
                    item.evidence_refs.append(evidence_id)
        self.store.save("ir", revised, meta=self._meta())
        return evidence, revised

    # --- Stage 4: deterministic BPMN + DMN compilation ------------------------
    def compile_bpmn(self) -> CompiledModel:
        process = Process.model_validate(self.store.require("ir"))
        model = BpmnCompiler().compile(process)
        self.store.save(
            "bpmn", model.bpmn_xml,
            meta=self._meta({"n_nodes": len(model.graph.nodes), "n_flows": len(model.graph.flows)}),
        )
        if model.dmn_xml is not None:
            self.store.save("dmn", model.dmn_xml, meta=self._meta({"n_decisions": len(model.graph.decisions)}))
        return model

    # --- convenience -----------------------------------------------------------
    def run_through_ir(self, path: Path, *, process_name: str = "") -> Process:
        self.ingest(path)
        self.extract_evidence()
        return self.interpret(process_name=process_name)
