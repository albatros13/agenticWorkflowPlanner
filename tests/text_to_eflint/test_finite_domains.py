"""Finite literal domains survive generation, validation, rendering and execution."""
import pytest

from agents.text_to_bpmn.pipeline.llm.mock import ScriptedLLMProvider
from agents.text_to_eflint.generation import EflintGenerator, EflintSpec, check_spec, parse_base_spec
from agents.text_to_eflint.generation.prompts import TASK_DRAFT, TASK_REPAIR, TASK_REVISE
from agents.text_to_eflint.generation.render import render_files
from agents.text_to_eflint.generation.simulator import EvalError, Simulator
from agents.text_to_eflint.generation.spec import Scenario, ScenarioStep, Statement
from agents.text_to_eflint.generation.syntax import Lit, Var, EflintSyntaxError, parse_expr, parse_program, parse_term, to_text


SOURCE = '''
Fact employee Identified by Employee.
Fact employer Identified by Employer.
Fact status Identified by Active, Expired.
Fact request Identified by employer * employee.
Fact submitted Identified by request.
Act submit Actor employee Related to request
    Creates submitted(request).
+employee(Employee).
+employer(Employer).
+request(Employer, Employee).
'''


def example():
    spec = parse_base_spec(SOURCE)
    spec.scenarios = [Scenario(name="submit", steps=[
        ScenarioStep(kind="query", term="submitted(request(Employer, Employee))", expect=False),
        ScenarioStep(kind="perform", term="submit(Employee, request(Employer, Employee))"),
        ScenarioStep(kind="query", term='submitted(request("Employer", "Employee"))'),
    ])]
    return spec


def test_capitalized_literals_are_strings_and_keep_their_spelling():
    for value in ("Employee", "UWV", "Data-subject", "Employee2"):
        e = parse_expr(value)
        assert e == Lit(value) == parse_expr(f'"{value}"')
        assert to_text(e) == value
    assert parse_expr("employee") == Var("employee")


@pytest.mark.parametrize("domain,values", [
    ("Employee", ("Employee",)),
    ("Active, Expired", ("Active", "Expired")),
    ('"Employee"', ("Employee",)),
    ('"in progress", Complete', ("in progress", "Complete")),
    ("1, 2", (1, 2)),
])
def test_finite_domains_render_as_atomic_comma_lists(domain, values):
    spec = parse_base_spec(f"Fact role Identified by {domain}.")
    assert spec.facts[0].atomic and spec.facts[0].domain_values == values
    assert check_spec(spec).ok
    files = render_files(spec)
    assert f"Fact role Identified by {domain}." in files["Ontology.eflint"]
    assert "Fact role" not in files["Norms.eflint"]
    assert parse_base_spec(files["spec.eflint"]).facts[0].domain_values == values


@pytest.mark.parametrize("domain", ["Employee * Employer", "Employee, employee", "employee, employer",
                                  "Employee,", "employee employer", "String *", "* employee"])
def test_invalid_domain_syntax_is_rejected(domain):
    with pytest.raises(EflintSyntaxError):
        parse_base_spec(f"Fact role Identified by {domain}.")


def test_singleton_roles_work_in_acts_and_nested_relations_after_round_trip():
    spec = example()
    report = check_spec(spec)
    assert report.ok, report.findings
    assert report.scenarios[0].passed
    assert [s.term for s in spec.instances] == ["employee(Employee)", "employer(Employer)"]
    files = render_files(spec)
    loaded = parse_base_spec(files["spec.eflint"])
    loaded.scenarios = spec.scenarios
    assert check_spec(loaded).ok
    program = parse_program(files["Scenario-1.eflint"], resolver=lambda path, _: (files[path], path))
    sim = Simulator.from_decls(program.decls)
    for st in program.statements:
        if st.kind == "assert":
            sim.postulate(st.term)
        elif st.kind == "perform":
            assert sim.perform(st.term)[1]
        elif st.kind == "query":
            assert sim.query(st.expr)


@pytest.mark.parametrize("term", ['employee("Alice")', "employee(Employer)", "request(Employer, Employer)"])
def test_out_of_domain_values_are_rejected_statically_and_at_runtime(term):
    spec = example()
    spec.initial_state.append(Statement(term=term))
    report = check_spec(spec, run_scenarios=False)
    assert "domain_value" in {f.code for f in report.errors}
    sim = Simulator.from_decls(parse_program(SOURCE).decls)
    with pytest.raises(EvalError, match="outside the domain"):
        sim.construct(parse_term(term), {})


def test_unbound_variables_and_undeclared_types_are_still_errors():
    spec = parse_base_spec("Fact employee Identified by person. +employee(employee).")
    assert {"unknown_type", "unbound_variable"} <= {f.code for f in check_spec(spec).errors}
    mixed = EflintSpec(facts=[{"name": "role", "identified_by": ["Employee", "1"]}])
    assert "mixed_domain" in {f.code for f in check_spec(mixed).errors}


def test_finite_domain_is_not_an_assertion_and_can_derive_instances():
    prog = parse_program('''
        Fact employee Identified by Employee, Colleague.
        Fact representative Identified by Employee Holds when representative == Employee.
        Act register Actor employee.
    ''')
    sim = Simulator.from_decls(prog.decls)
    assert not sim.query(parse_expr("employee(Employee)"))
    assert not sim.query(parse_expr("Enabled(register(Employee))"))
    assert sim.query(parse_expr("representative(Employee)"))
    assert sim.domain("employee") == ["Employee", "Colleague"]
    sim.postulate(parse_term("employee(Employee)"))
    assert sim.query(parse_expr("Enabled(register(Employee))"))
    assert not sim.query(parse_expr("Forall employee: employee(employee)"))
    sim.postulate(parse_term("employee(Colleague)"))
    assert sim.query(parse_expr("Forall employee: employee(employee)"))
    sim.postulate(parse_term("employee(Employee)"), value=False)
    assert not sim.query(parse_expr("Enabled(register(Employee))"))
    assert sim.domain("employee") == ["Employee", "Colleague"]
    report = check_spec(parse_base_spec('Fact representative Identified by Employee Holds when representative == Employee.'))
    assert report.ok and "guard_on_atomic" not in {f.code for f in report.warnings}


def test_requested_singleton_domains_are_accepted_without_repair():
    provider = ScriptedLLMProvider({TASK_DRAFT: example().model_dump()})
    result = EflintGenerator(provider, use_reference=False).generate(
        "An employee may submit a request.", domain_context="Use singleton domains named after each role.")
    assert result.status == "succeeded" and result.rounds == 0
    assert "Fact employee Identified by Employee." in result.files["Ontology.eflint"]
    assert "singleton domains" in provider.calls[0].system


def test_revision_and_repair_keep_domain_instructions():
    good = example()
    broken = good.model_copy(deep=True)
    broken.scenarios[0].steps[1].term = "submit(Employee)"
    provider = ScriptedLLMProvider({TASK_REVISE: broken.model_dump(), TASK_REPAIR: good.model_dump()})
    context = "Use singleton domains named after each role."
    instruction = "Change employee to Fact employee Identified by Employee."
    result = EflintGenerator(provider, use_reference=False).generate(
        "An employee may submit a request.", base_spec=parse_base_spec("Fact employee Identified by String."),
        domain_context=context, change_instructions=instruction)
    assert result.status == "succeeded" and result.rounds == 1
    assert result.spec.facts[0].identified_by == ["Employee"]
    assert all(context in c.prompt and instruction in c.prompt for c in provider.calls)
