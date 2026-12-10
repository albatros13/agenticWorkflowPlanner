"""BPMN -> Petriflow, one test per rule, and the soundness check."""
import pytest

pytest.importorskip("lxml")

from agents.petriflow_generator.compiler import BpmnConversionError, compile_bpmn
from agents.petriflow_generator.model import InvalidPetriflow, read_xml, schema_errors, to_xml
from agents.petriflow_generator.validation import check_soundness

from ._samples import AND, DEADLOCK, LOOP, MINIMAL, XOR, bpmn, flow, lanes, xor


def made(xml, **kw):
    return compile_bpmn(xml, **kw)[0]


def step(model, label):
    return next(t for t in model.transitions if t.label == label)


def sound(xml, max_states=20_000):
    return check_soundness(made(xml), max_states=max_states, timeout_s=5)


def codes(findings):
    return [f.code for f in findings]


@pytest.mark.parametrize("xml", [MINIMAL, XOR, AND, LOOP, DEADLOCK, xor()])
def test_conforms_to_the_schema_and_is_read_back(xml):
    model = made(xml)
    text = to_xml(model)
    assert schema_errors(text) == []
    assert read_xml(text) == model and to_xml(made(xml)) == text


def test_every_step_becomes_one_transition_with_its_id():
    model = made(XOR)
    assert [t.id for t in model.transitions] == ["S", "V", "G1", "A", "R", "G2", "E"]
    assert [t.auto for t in model.transitions] == [True, False, False, False, False, True, True]
    assert [(p.id, p.tokens) for p in model.places if p.tokens] == [("p_S", 1)]


def test_branches_merge_in_one_place_and_parallel_ones_wait_in_their_own():
    merge = {a.source for a in made(XOR).arcs if a.target == "G2"}
    assert len(merge) == 1
    join = {a.source for a in made(AND).arcs if a.target == "G2"}
    assert len(join) == 2


def test_a_decision_is_a_choice_that_weighs_the_arcs():
    model = made(xor())
    gate = step(model, "Good?")
    assert model.options(gate) == {"go_y": "yes", "go_n": "no"}
    assert [(a.weight, a.reference) for a in model.arcs if a.source == "G"] == [(0, "go_y"), (0, "go_n")]
    text = to_xml(model)
    assert 'change go_y value { choose_G.value == "go_y" ? 1 : 0 }' in text
    assert '<actions phase="pre">' in text


def test_labels_never_get_into_the_actions():
    text = to_xml(made(xor(yes="&quot;; evil() //]]&gt;")))
    action = text[text.index("<action "):text.index("</action>")]
    assert "evil" not in action and 'evil() //]]&gt;' in text
    assert schema_errors(text) == []


def test_lanes_become_roles_and_a_decision_belongs_to_the_step_before():
    model, findings = compile_bpmn(xor(lanes(Doctor="W", Unassigned="G A", Nurse="B")))
    roles = {t.label: model.role_titles(t) for t in model.transitions if not t.auto}
    assert roles == {"Work": ["Doctor"], "Good?": ["Doctor"], "Accept": ["Staff"], "Reject": ["Nurse"]}
    warning = next(f for f in findings if f.code == "no_performer")
    assert warning.element_ids == ["A"]
    assert "<defaultRole>false</defaultRole>" in to_xml(model)


def test_ids_are_valid_and_unique():
    xml = bpmn('<startEvent id="1-a"/><task id="class" name="T"/><endEvent id="n_1_a"/>'
               + flow("f", "1-a", "class") + flow("g", "class", "n_1_a"))
    model = made(xml)
    assert [t.id for t in model.transitions] == ["n_1_a", "n_class", "n_1_a_2"]
    assert schema_errors(to_xml(model)) == []


@pytest.mark.parametrize("element", ["inclusiveGateway", "eventBasedGateway", "intermediateCatchEvent", "callActivity"])
def test_unsupported_elements_are_errors(element):
    xml = bpmn(f'<startEvent id="S"/><{element} id="X"/><endEvent id="E"/>' + flow("f1", "S", "X") + flow("f2", "X", "E"))
    with pytest.raises(BpmnConversionError) as error:
        compile_bpmn(xml)
    assert codes(error.value.findings) == ["unsupported_bpmn_element"] and error.value.findings[0].element_ids == ["X"]


@pytest.mark.parametrize("xml, code", [
    ("<x", "malformed_xml"), ("<x/>", "not_bpmn"), ('<!DOCTYPE a [<!ENTITY b "c">]><a>&b;</a>', "dtd_not_allowed"),
    (bpmn('<task id="A"/><endEvent id="E"/>' + flow("f", "A", "E")), "not_one_start"),
    (MINIMAL.replace('targetRef="E"', 'targetRef="nowhere"'), "dangling_flow"),
    (MINIMAL.replace('<task id="A" name="Do work"/>', '<subProcess id="A"><task id="I"/></subProcess>'), "subprocess_content"),
    (MINIMAL.replace('<task id="A" name="Do work"/>', '<task id="A"><multiInstanceLoopCharacteristics/></task>'), "unsupported_bpmn_element"),
])
def test_bad_bpmn(xml, code):
    with pytest.raises(BpmnConversionError) as error:
        compile_bpmn(xml)
    assert code in codes(error.value.findings)


def test_an_empty_subprocess_is_a_task():
    model, findings = compile_bpmn(MINIMAL.replace("<task", "<subProcess"))
    assert not step(model, "Do work").auto and "empty_subprocess" in codes(findings)


def test_positions_are_not_negative_and_do_not_overlap():
    model = made(AND)
    at = [(n.x, n.y) for n in (*model.transitions, *model.places)]
    assert min(min(p) for p in at) >= 0 and len(set(at)) == len(at)


# --- soundness -------------------------------------------------------------------------------
@pytest.mark.parametrize("xml", [MINIMAL, XOR, AND, LOOP, xor()])
def test_good_models_pass(xml):
    verdict, detail, findings = sound(xml)
    assert verdict == "passed" and not findings


def test_a_deadlock_names_the_step_that_waits():
    verdict, _, findings = sound(DEADLOCK)
    assert verdict == "failed"
    messages = [f.message for f in findings if f.code == "deadlock"]
    assert len(messages) == 2 and all("“Both”" in m for m in messages)
    assert "“Approve” arrived, but “Reject” will not" in messages[0]
    assert findings[0].element_ids == ["G2"]


def test_a_step_without_incoming_flow_never_runs():
    xml = MINIMAL.replace("<endEvent", '<task id="X" name="Lost"/><endEvent') .replace("</process>", flow("f9", "X", "E") + "</process>")
    _, warnings = compile_bpmn(xml)
    verdict, _, findings = sound(xml)
    assert "no_incoming_flow" in codes(warnings) and verdict == "failed"
    assert [f.element_ids for f in findings if f.code == "never_runs"] == [["X"]]


def test_endless_loop():
    xml = bpmn('<startEvent id="S"/><exclusiveGateway id="G"/><task id="A"/><task id="B"/><endEvent id="E"/>'
               + flow("f1", "S", "G") + flow("f2", "G", "A") + flow("f3", "A", "A") + flow("f4", "G", "B") + flow("f5", "B", "E"))
    verdict, _, findings = sound(xml)
    assert verdict == "failed" and "endless_loop" in codes(findings)


def test_unbounded():
    xml = bpmn('<startEvent id="S"/><task id="A" name="Again"/><task id="B"/><endEvent id="E"/>'
               + flow("f1", "S", "A") + flow("f2", "A", "A") + flow("f3", "A", "B") + flow("f4", "B", "E"))
    verdict, _, findings = sound(xml)
    assert verdict == "failed" and codes(findings) == ["unbounded"]


def test_not_checked_when_there_are_too_many_states():
    assert sound(XOR, max_states=2)[0] == "not_checked"


@pytest.mark.parametrize("xml", ["<a/>", "no xml", "<document><id>x</id></document>",
                                 '<!DOCTYPE document [<!ENTITY b "c">]><document>&b;</document>'])
def test_what_is_not_petriflow_is_refused(xml):
    with pytest.raises(InvalidPetriflow):
        read_xml(xml)
