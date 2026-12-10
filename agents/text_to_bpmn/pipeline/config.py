"""Central configuration.

Secrets are read from the environment (optionally seeded from a local ``.env``)
and are **never** logged or embedded in prompts (guideline Step 18). Prompt and
pipeline versions live here so artifacts can be keyed by them (Step 17).
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Bump these when behaviour changes so audit artifacts remain distinguishable.
PIPELINE_VERSION = "0.1.0"
PROMPT_VERSION = "2026-09-11"

# config.py lives at agents/text_to_bpmn/pipeline/config.py -> repo root is 4 levels up.
REPO_ROOT = Path(__file__).resolve().parents[3]

# Resources bundled with the text->BPMN agent (terminology config, OMG XSDs) live inside the
# pipeline package so the agent is self-contained and deployable on its own.
PIPELINE_ROOT = Path(__file__).resolve().parents[0]

# The single place the default models are defined (override with ANTHROPIC_MODEL / OPENAI_MODEL).
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-4-6"
DEFAULT_OPENAI_MODEL = "gpt-4o"

# How much one model answer may contain (override the default with TEXT_TO_BPMN_MAX_OUTPUT_TOKENS).
# Too low a limit cuts the process structure off and fails the run; gpt-4o allows at most 16,384.
DEFAULT_MAX_TOKENS = 16_000
MIN_MAX_TOKENS = 1_024
MAX_MAX_TOKENS = 64_000


def load_dotenv(path: Path | None = None, *, override: bool = False) -> None:
    """Seed ``os.environ`` from a ``.env`` file without a third-party dependency.

    Existing environment values win unless ``override`` is set. Values are not
    returned or logged.
    """
    path = path or (REPO_ROOT / ".env")
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip("'\"")
        if override or key not in os.environ:
            os.environ[key] = value


@dataclass(frozen=True)
class Settings:
    """Runtime configuration resolved from the environment."""

    llm_provider: str = "mock"  # "mock" | "anthropic" | "openai" | "local"
    anthropic_model: str = DEFAULT_ANTHROPIC_MODEL
    openai_model: str = DEFAULT_OPENAI_MODEL
    prompt_version: str = PROMPT_VERSION
    pipeline_version: str = PIPELINE_VERSION
    max_tokens: int = DEFAULT_MAX_TOKENS

    @classmethod
    def from_env(cls) -> "Settings":
        load_dotenv()
        return cls(
            llm_provider=os.getenv("LLM_PROVIDER", "mock"),
            anthropic_model=os.getenv("ANTHROPIC_MODEL", DEFAULT_ANTHROPIC_MODEL),
            openai_model=os.getenv("OPENAI_MODEL", DEFAULT_OPENAI_MODEL),
            max_tokens=int(os.getenv("TEXT_TO_BPMN_MAX_OUTPUT_TOKENS") or DEFAULT_MAX_TOKENS),
        )
