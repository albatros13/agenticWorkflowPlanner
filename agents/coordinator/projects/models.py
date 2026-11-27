"""Project domain model.

A ``Project`` is the unit the coordinator manages across sessions. It *references* pipeline
runs (which stay under ``runs/``) rather than duplicating artifacts, and carries the current
lifecycle ``state`` (an id from ``config/project-states.json``) plus an audit ``history``.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field, model_validator


def _now() -> datetime:
    return datetime.now(timezone.utc)


class HistoryEntry(BaseModel):
    """One coordinator action recorded on the project's audit trail."""

    ts: datetime = Field(default_factory=_now)
    intent: str
    action: str | None = None
    agent: str | None = None
    from_state: str | None = None
    to_state: str | None = None
    summary: str = ""


class ProjectRef(BaseModel):
    """Lightweight list item (avoids loading full projects for listings/search)."""

    id: str
    name: str
    state: str
    updated_at: datetime


class Project(BaseModel):
    id: str
    user_id: str
    name: str
    description: str = ""
    legal_text: str = ""
    state: str  # current lifecycle state id
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)
    runs: list[str] = Field(default_factory=list)  # run_ids produced by sub-agents
    history: list[HistoryEntry] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    # References to agent-owned records (proposals, conversations), keyed by agent name. Each
    # coordinator command module defines and reads the structure of its own agent's entry.
    agent_refs: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _read_legacy_references(cls, data):
        """Read projects saved before ``agent_refs`` existed. Their two agent-specific fields move
        into it, and the recent qualification proposals, then only recorded in history summaries,
        are recovered here (newest first). This is the only place history text is parsed."""
        if not isinstance(data, dict) or "agent_refs" in data:
            return data
        data = dict(data)
        conversation = data.pop("qualification_conversation", None)
        property_proposal = data.pop("latest_property_proposal", None)
        refs: dict[str, dict[str, Any]] = {}
        qualification = {}
        if conversation:
            qualification["conversation"] = (conversation.model_dump(mode="json")
                                             if isinstance(conversation, BaseModel) else conversation)
        prefix, runs, recent = "Qualification proposal ", data.get("runs") or [], []
        for entry in reversed(data.get("history") or []):
            agent, summary = ((entry.get("agent"), entry.get("summary", "")) if isinstance(entry, dict)
                              else (entry.agent, entry.summary))
            proposal_id = summary[len(prefix):]
            if (agent == "qualification_proposer" and summary.startswith(prefix) and proposal_id in runs
                    and proposal_id not in recent):
                recent.append(proposal_id)
                if len(recent) == 5:
                    break
        if recent:
            qualification.update(latest_proposal=recent[0], recent_proposals=recent)
        if qualification:
            refs["qualification_proposer"] = qualification
        if property_proposal:
            refs["eflint_property_author"] = {"latest_proposal": property_proposal}
        data["agent_refs"] = refs
        return data

    def ref(self) -> ProjectRef:
        return ProjectRef(id=self.id, name=self.name, state=self.state, updated_at=self.updated_at)

    def record(self, entry: HistoryEntry) -> None:
        self.history.append(entry)
        self.updated_at = _now()
