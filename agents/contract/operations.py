"""Run one operation of an agent and report what goes wrong in the same way everywhere."""
from __future__ import annotations

from typing import Callable

from .models import AgentRequest, AgentResult, JobStatus


class NotFound(LookupError):
    """What the request refers to does not exist."""


class Conflict(RuntimeError):
    """The request is based on something that has changed since."""


class Unavailable(RuntimeError):
    """Something that the operation needs, such as an LLM, cannot be used."""


_CODES = ((NotFound, "not_found"), (Conflict, "conflict"), (Unavailable, "unavailable"), (ValueError, "invalid"))


def error_code(exc: Exception) -> str | None:
    return next((code for kind, code in _CODES if isinstance(exc, kind)), None)


def run_operation(agent: str, request: AgentRequest, operation: Callable[[dict], dict]) -> AgentResult:
    """The result of ``operation(payload)``, which returns the output; its errors become failed results."""
    def result(**fields) -> AgentResult:
        return AgentResult(agent=agent, intent=request.intent, **fields)

    try:
        output = operation(request.payload)
    except tuple(kind for kind, _ in _CODES) as exc:
        return result(status=JobStatus.failed, error=str(exc),
                      error_code=error_code(exc))
    return result(output=output, artifacts_ref=output.get("ref"))


def text_field(payload: dict, name: str, *, required: bool = True) -> str:
    value = payload.get(name)
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValueError(f"payload.{name} must be a non-empty text.")
    return value


def two_sources(payload: dict, load: Callable[[str], object], read: Callable[[str], object]) -> list:
    """The two things to compare: stored ones (``refs``), or documents (``a`` and ``b``)."""
    refs = payload.get("refs")
    if refs is not None:
        if not isinstance(refs, list) or len(refs) != 2 or not all(isinstance(r, str) for r in refs):
            raise ValueError("payload.refs must name the two models to compare.")
        return [load(ref) for ref in refs]
    if payload.get("a") is None or payload.get("b") is None:
        raise ValueError("payload.refs, or payload.a and payload.b, are required.")
    return [read(text_field(payload, side)) for side in "ab"]


# The payload of a comparison, for the manifests.
COMPARE_SCHEMA = {
    "type": "object",
    "properties": {
        "refs": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2,
                 "description": "two stored models"},
        "a": {"type": "string", "description": "or: a model"},
        "b": {"type": "string", "description": "and another"},
        "explain": {"type": "boolean", "description": "also have the LLM explain the differences"},
    },
    "anyOf": [{"required": ["refs"]}, {"required": ["a", "b"]}],
}
REF_SCHEMA = {"type": "object", "properties": {"ref": {"type": "string"}}, "required": ["ref"]}
