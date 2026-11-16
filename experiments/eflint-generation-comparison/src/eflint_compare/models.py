from __future__ import annotations

import json
from importlib.resources import files
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ._vendor.spec import EflintSpec, Scenario, ScenarioStep
from ._vendor.syntax import parse_term

Method = Literal["json", "direct"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Fact(StrictModel):
    name: str
    identified_by: list[str]
    holds_when: str | None


class Duty(StrictModel):
    name: str
    holder: str
    claimant: str
    related_to: list[str]
    violated_when: str | None


class Act(StrictModel):
    name: str
    actor: str
    recipient: str | None
    related_to: list[str]
    holds_when: str | None
    creates: list[str]
    terminates: list[str]


class GeneratedSpec(StrictModel):
    """Production-style declaration fields, without generation of tests or metadata."""

    facts: list[Fact]
    duties: list[Duty]
    acts: list[Act]

    def to_spec(self) -> EflintSpec:
        return EflintSpec.model_validate(self.model_dump())

    @classmethod
    def from_spec(cls, spec: EflintSpec) -> GeneratedSpec:
        return cls(**{
            key: [model(**{field: getattr(item, field) for field in model.model_fields}) for item in getattr(spec, key)]
            for key, model in (("facts", Fact), ("duties", Duty), ("acts", Act))
        })


class FactSignature(StrictModel):
    kind: Literal["facts"]
    identified_by: list[str] = Field(min_length=1)


class DutySignature(StrictModel):
    kind: Literal["duties"]
    holder: str
    claimant: str
    related_to: list[str]


class ActSignature(StrictModel):
    kind: Literal["acts"]
    actor: str
    recipient: str | None
    related_to: list[str]


class TestStep(ScenarioStep):
    model_config = ConfigDict(extra="forbid", strict=True)


class TestScenario(Scenario):
    model_config = ConfigDict(extra="forbid", strict=True)
    name: str = Field(min_length=1)
    steps: list[TestStep] = Field(min_length=1)


class Case(StrictModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    title: str
    text: str = Field(min_length=1)
    vocabulary: str = Field(min_length=1)
    required_signatures: dict[str, Annotated[FactSignature | DutySignature | ActSignature, Field(discriminator="kind")]] = Field(default_factory=dict)
    initial_state: list[str]
    repair_scenarios: list[TestScenario] = Field(min_length=1)
    test_scenarios: list[TestScenario] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_scenarios(self):
        names = [s.name for s in (*self.repair_scenarios, *self.test_scenarios)]
        if len(names) != len(set(names)):
            raise ValueError("scenario names must be unique across repair and held-out tests")
        for term in self.initial_state:
            parse_term(term)
        for scenario in (*self.repair_scenarios, *self.test_scenarios):
            for step in scenario.steps:
                parse_term(step.term)
        return self


def load_cases(directory: Path | None = None, selected: list[str] | None = None) -> list[Case]:
    root = directory if directory is not None else files("eflint_compare") / "data" / "cases"
    cases = [Case.model_validate_json(p.read_text(encoding="utf-8"))
             for p in sorted(root.iterdir(), key=lambda p: p.name) if p.name.endswith(".json")]
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate case IDs")
    if selected:
        missing = set(selected) - set(ids)
        if missing:
            raise ValueError(f"unknown cases: {', '.join(sorted(missing))}")
        cases = [c for c in cases if c.id in selected]
    if not cases:
        raise ValueError("no benchmark cases found")
    return cases


def canonical_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
