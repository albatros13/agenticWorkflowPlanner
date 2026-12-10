"""Environment-backed limits for the Petriflow generator."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Limits:
    max_input_bytes: int = 2_000_000          # BPMN XML / IR JSON / uploaded Petriflow
    max_states: int = 20_000                  # states explored by the soundness check
    soundness_timeout_s: float = 5.0          # wall-clock budget for the soundness check

    @classmethod
    def from_env(cls) -> "Limits":
        return cls(
            max_input_bytes=int(os.getenv("PETRIFLOW_MAX_INPUT_BYTES", cls.max_input_bytes)),
            max_states=int(os.getenv("PETRIFLOW_MAX_STATES", cls.max_states)),
            soundness_timeout_s=float(os.getenv("PETRIFLOW_SOUNDNESS_TIMEOUT_S", cls.soundness_timeout_s)),
        )
