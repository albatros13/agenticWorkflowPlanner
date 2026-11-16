from __future__ import annotations

from dataclasses import asdict, dataclass, field

from ._vendor.checks import check_spec
from ._vendor.convert import program_to_spec
from ._vendor.render import render_single
from ._vendor.spec import EflintSpec, Statement
from ._vendor.syntax import literal_domain, parse_program
from .models import Case, GeneratedSpec, Method


@dataclass
class Evaluation:
    format_valid: bool = False
    syntax_valid: bool = False
    static_valid: bool = False
    development_passed: bool = False
    passed: bool = False
    tests_passed: int = 0
    tests_total: int = 0
    errors: list[str] = field(default_factory=list)
    # Only these errors can reach the repair prompt; held-out findings stay in test_results.
    repair_errors: list[str] = field(default_factory=list)
    test_results: list[dict] = field(default_factory=list)
    source: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def declarations(source: str) -> EflintSpec:
    program = parse_program(source)
    if not program.decls:
        raise ValueError("output must contain declarations")
    if any(st.kind != "decl" for st in program.statements):
        raise ValueError("output must contain declarations only; state and tests are supplied externally")
    return program_to_spec(program)


def contract_errors(spec: EflintSpec, case: Case) -> list[str]:
    declarations_by_name = {d.name: (kind, d) for kind in ("facts", "duties", "acts") for d in getattr(spec, kind)}
    errors = []
    for name, expected in case.required_signatures.items():
        if name not in declarations_by_name:
            errors.append(f"vocabulary: missing declaration {name}")
            continue
        kind, declaration = declarations_by_name[name]
        for key, value in expected.model_dump().items():
            actual = kind if key == "kind" else getattr(declaration, key, None)
            if key == "identified_by" and literal_domain(value) is not None:
                actual, value = literal_domain(actual or []), literal_domain(value)
            if actual != value:
                errors.append(f"vocabulary: {name}.{key} must be {value!r}, got {actual!r}")
    return errors


def evaluate(raw: str, method: Method, case: Case) -> Evaluation:
    result = Evaluation(tests_total=len(case.test_scenarios))
    try:
        if method == "json":
            generated = GeneratedSpec.model_validate_json(raw)
            result.format_valid = True
            result.source = render_single(generated.to_spec())
        else:
            result.source = raw
        # Both arms must pass the same parser on their actual eFLINT artifact.
        parse_program(result.source)
        result.syntax_valid = True
        spec = declarations(result.source)
        result.format_valid = True
        # Evidence extraction is outside this controlled comparison for BOTH methods.
        for declaration in (*spec.facts, *spec.acts, *spec.duties):
            declaration.source = "domain model"
        spec.initial_state = [Statement(term=t) for t in case.initial_state]
        static = check_spec(spec, run_scenarios=False)
        result.errors = contract_errors(spec, case) + [f"{f.element}: {f.message}" for f in static.errors]
        result.repair_errors = list(result.errors)
        if result.errors:
            return result
        result.static_valid = True
        spec.scenarios = case.repair_scenarios
        development = check_spec(spec)
        result.repair_errors = [f"{f.element}: {f.message}" for f in development.errors]
        result.development_passed = (development.ok and len(development.scenarios) == len(case.repair_scenarios)
                                     and all(s.passed for s in development.scenarios))
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        message = f"{type(exc).__name__}: {exc}"
        result.errors.append(message)
        result.repair_errors.append(message)
        return result
    try:
        spec.scenarios = case.test_scenarios
        held_out = check_spec(spec)
        result.tests_passed = sum(s.passed for s in held_out.scenarios)
        result.test_results = [s.model_dump(mode="json") for s in held_out.scenarios]
        result.errors = result.repair_errors + [f"{f.element}: {f.message}" for f in held_out.errors]
        result.passed = result.development_passed and held_out.ok and result.tests_passed == result.tests_total
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        message = f"{type(exc).__name__}: {exc}"
        result.errors.append(message)
    return result
