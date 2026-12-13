"""What the agent takes and returns. Other agents may rely on this; only the mapping itself is missing."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class MapTermsRequest(BaseModel):
    text: str = Field(min_length=1, description="The text to locate terms in.")
    ontology: str | None = Field(default=None, description="The ontology to map to; by default the agent chooses.")


class TermMapping(BaseModel):
    surface_form: str = Field(min_length=1, description="The term, exactly as it is written in the text.")
    start: int | None = Field(default=None, ge=0, description="Where the term first occurs: offset in the text.")
    normalized_label: str | None = Field(default=None, description="What the ontology calls it.")
    ontology: str | None = None
    concept_id: str | None = None
    match_type: Literal["exact", "synonym", "partial", "none"] = "none"  # none: not in the ontology
    confidence: float = Field(default=0.0, ge=0, le=1)


class MapTermsResponse(BaseModel):
    mappings: list[TermMapping]
