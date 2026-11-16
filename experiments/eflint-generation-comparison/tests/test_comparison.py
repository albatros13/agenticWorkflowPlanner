from __future__ import annotations

import json
from importlib.resources import files

import pytest

from eflint_compare.cli import main
from eflint_compare.evaluate import declarations, evaluate
from eflint_compare.models import GeneratedSpec, load_cases
from eflint_compare.providers import FixtureProvider, Reply
from eflint_compare.runner import Config, run, run_one


def reference(case_id):
    return (files("eflint_compare") / "data" / "references" / f"{case_id}.eflint").read_text()


def response(source, method):
    return source if method == "direct" else GeneratedSpec.from_spec(declarations(source)).model_dump_json()


class Scripted:
    name = "scripted"
    model = "test-model"

    def __init__(self, replies):
        self.replies = iter(replies)
        self.requests = []

    def complete(self, **request):
        self.requests.append(request)
        value = next(self.replies)
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, Reply) else Reply(value, self.model, 10, 20)


@pytest.mark.parametrize("case", load_cases(), ids=lambda c: c.id)
@pytest.mark.parametrize("method", ["json", "direct"])
def test_reference_rules_pass_independent_scenarios(case, method):
    result = evaluate(response(reference(case.id), method), method, case)
    assert result.passed, result.errors
    assert result.tests_passed == len(case.test_scenarios)


@pytest.mark.parametrize("method", ["json", "direct"])
def test_semantically_wrong_but_syntactically_valid_rule_fails_held_out(method):
    case = load_cases(selected=["access-exception"])[0]
    source = reference(case.id).replace(" && !suspended(member)", "")
    result = evaluate(response(source, method), method, case)
    assert result.syntax_valid and result.static_valid and result.development_passed
    assert not result.passed
    assert result.tests_passed == len(case.test_scenarios) - 1
    assert not result.repair_errors


@pytest.mark.parametrize("method", ["json", "direct"])
def test_held_out_failure_is_not_repaired_or_leaked(method, tmp_path):
    case = load_cases(selected=["access-exception"])[0]
    source = reference(case.id).replace(" && !suspended(member)", "")
    provider = Scripted([response(source, method)])
    row = run_one(provider, case, method, 1, Config(max_repairs=5), tmp_path / method)
    assert row["calls"] == 1 and not row["final_pass"]
    assert row["development_passed"]
    for scenario in case.test_scenarios:
        assert scenario.name not in provider.requests[0]["prompt"]


@pytest.mark.parametrize("method", ["json", "direct"])
def test_parse_failure_can_be_repaired_with_usage_accumulated(method, tmp_path):
    case = load_cases(selected=["consent"])[0]
    provider = Scripted(["broken output", response(reference(case.id), method)])
    row = run_one(provider, case, method, 1, Config(), tmp_path / method)
    assert not row["first_pass"] and row["final_pass"]
    assert row["repairs"] == 1 and row["selected_attempt"] == 1
    assert row["input_tokens"] == 20 and row["output_tokens"] == 40
    assert "VALIDATION FEEDBACK" in provider.requests[1]["prompt"]
    assert (tmp_path / method / "attempt-0" / "response.txt").read_text() == "broken output"


def test_failed_repair_retains_better_candidate(tmp_path):
    case = load_cases(selected=["consent"])[0]
    # Valid syntax, but processing can never run; the next repair destroys syntax.
    source = reference(case.id).replace("Holds when consent(subject, controller, purpose)", "Holds when False")
    provider = Scripted([source, "broken"])
    row = run_one(provider, case, "direct", 1, Config(max_repairs=1), tmp_path / "repair")
    assert row["selected_attempt"] == 0
    assert row["final_syntax_valid"] and not row["final_pass"]
    assert (tmp_path / "repair" / "selected.eflint").read_text() == source


def test_held_out_expectations_never_enter_development_repair(tmp_path):
    case = load_cases(selected=["consent"])[0]
    source = reference(case.id).replace("Holds when consent(subject, controller, purpose)", "Holds when False")
    provider = Scripted([source, reference(case.id)])
    run_one(provider, case, "direct", 1, Config(), tmp_path / "repair")
    prompt = provider.requests[1]["prompt"]
    assert "Consent permits processing" in prompt
    for scenario in case.test_scenarios:
        assert scenario.name not in prompt


@pytest.mark.parametrize("method", ["json", "direct"])
def test_missing_and_changed_vocabulary_are_rejected(method):
    case = load_cases(selected=["expense-boundary"])[0]
    source = reference(case.id).replace("Fact employer Identified by Company.", "Fact employer Identified by String.")
    result = evaluate(response(source, method), method, case)
    assert not result.static_valid
    assert any("employer.identified_by" in e for e in result.repair_errors)


def test_generated_state_and_tests_cannot_override_evaluation():
    case = load_cases(selected=["consent"])[0]
    source = reference(case.id) + '\n+consent("alice", "acme", "research").\n'
    result = evaluate(source, "direct", case)
    assert not result.format_valid and not result.passed
    payload = GeneratedSpec.from_spec(declarations(reference(case.id))).model_dump()
    payload["scenarios"] = []
    assert not evaluate(json.dumps(payload), "json", case).format_valid


def test_actual_rendered_json_source_is_parsed():
    case = load_cases(selected=["consent"])[0]
    payload = GeneratedSpec.from_spec(declarations(reference(case.id))).model_dump()
    payload["acts"][0]["holds_when"] = "consent("
    result = evaluate(json.dumps(payload), "json", case)
    assert result.format_valid and not result.syntax_valid and not result.passed


def test_empty_program_does_not_count_as_success():
    case = load_cases()[0]
    assert not evaluate("", "direct", case).passed
    assert not evaluate('{"facts": [], "acts": [], "duties": []}', "json", case).passed


def test_truncated_output_is_failure_even_if_it_happens_to_parse(tmp_path):
    case = load_cases()[0]
    provider = Scripted([Reply(reference(case.id), "test-model", 10, 20, error="truncated")])
    row = run_one(provider, case, "direct", 1, Config(max_repairs=0), tmp_path / "truncated")
    assert not row["first_pass"] and not row["final_pass"]
    assert row["output_tokens"] == 20


def test_provider_failure_does_not_drop_paired_run_or_invent_usage(tmp_path):
    provider = Scripted([RuntimeError("API unavailable"), RuntimeError("API unavailable")])
    report = run(provider, load_cases()[:1], Config(max_repairs=0), tmp_path, progress=lambda _: None)
    assert report["completed"] and len(report["runs"]) == 2
    assert report["summary"]["paired"]["neither_pass"] == 1
    for method in ("json", "direct"):
        assert report["summary"][method]["infrastructure_failures"] == 1
        assert report["summary"][method]["mean_input_tokens"] is None


def test_fixture_run_writes_reproducible_artifacts_without_overwriting(tmp_path):
    report = run(FixtureProvider(), load_cases(), Config(repeats=2), tmp_path, progress=lambda _: None)
    assert len(report["runs"]) == 16 and report["summary"]["paired"]["both_pass"] == 8
    assert report["mode"] == "fixture" and report["completed"]
    assert (tmp_path / "report.json").is_file() and (tmp_path / "runs.csv").is_file()
    assert "not an LLM benchmark" in (tmp_path / "summary.md").read_text()
    again = run(FixtureProvider(), load_cases(), Config(repeats=2), tmp_path / "again", progress=lambda _: None)
    assert report["schedule"] == again["schedule"] and report["case_sha256"] == again["case_sha256"]
    with pytest.raises(ValueError, match="not empty"):
        run(FixtureProvider(), load_cases(), Config(), tmp_path)


def test_invalid_case_selection_and_cli_configuration_fail(tmp_path):
    with pytest.raises(ValueError, match="unknown cases"):
        load_cases(selected=["missing"])
    with pytest.raises(ValueError, match="positive"):
        run(FixtureProvider(), load_cases(), Config(repeats=0), tmp_path)
    with pytest.raises(SystemExit) as exc:
        main(["demo", "--out", str(tmp_path), "--repeats", "0"])
    assert exc.value.code == 2
