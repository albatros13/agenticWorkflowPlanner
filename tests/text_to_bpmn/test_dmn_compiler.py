"""Guideline Step 6: deterministic DMN decision-table generation."""
from lxml import etree

from agents.text_to_bpmn.pipeline.bpmn.compiler import BpmnCompiler
from agents.text_to_bpmn.pipeline.bpmn.namespaces import DMN
from agents.text_to_bpmn.pipeline.validation.schema import validate_dmn

from agents.text_to_bpmn.pipeline.ir.models import Threshold

from .._ir_fixtures import xor_threshold


def _texts(xml, local):
    doc = etree.fromstring(xml.encode())
    return [e.text for e in doc.iter(f"{{{DMN}}}{local}")]


def test_thresholded_decision_produces_valid_dmn():
    model = BpmnCompiler().compile(xor_threshold())
    assert model.dmn_xml is not None
    result = validate_dmn(model.dmn_xml)
    assert result.ok, result.errors


def test_decision_table_has_input_measure_and_feel_rules():
    dmn = BpmnCompiler().compile(xor_threshold()).dmn_xml
    doc = etree.fromstring(dmn.encode())

    # One decision table with the measure as its input.
    assert doc.find(f".//{{{DMN}}}decisionTable") is not None
    input_texts = _texts(dmn, "text")
    assert "IPSS improvement" in input_texts

    # FEEL unary tests derived from the branch conditions (>= 25 and < 25).
    joined = " ".join(t for t in input_texts if t)
    assert ">= 25" in joined
    assert "< 25" in joined

    # Output entries are quoted FEEL string literals naming the branch targets.
    assert any('"Continue treatment"' == t for t in input_texts)
    assert any('"Refer back to urologist"' == t for t in input_texts)


def _with_thresholds(thresholds, conditions):
    process = xor_threshold()
    decision = next(e for e in process.elements if e.thresholds)
    decision.thresholds = [Threshold(**t) for t in thresholds]
    for rel, condition in zip([r for r in process.outgoing(decision.id) if r.condition], conditions):
        rel.condition = condition
    model = BpmnCompiler().compile(process)
    assert validate_dmn(model.dmn_xml).ok
    doc = etree.fromstring(model.dmn_xml.encode())
    labels = [e.get("label") for e in doc.iter(f"{{{DMN}}}input")]
    rows = [[e.findtext(f"{{{DMN}}}text") for e in rule.iter(f"{{{DMN}}}inputEntry")]
            for rule in doc.iter(f"{{{DMN}}}rule")]
    return labels, rows, _texts(model.dmn_xml, "text")


def test_units_are_in_the_label_and_the_tests_stay_numeric():
    labels, rows, texts = _with_thresholds(
        [{"measure": "PSA", "operator": ">", "value": 10, "unit": "ng/mL"}], ["PSA > 10 ng/mL", "PSA at most 10 ng/mL"])
    assert labels == ["PSA (ng/mL)"] and rows == [["> 10"], ["<= 10"]]
    assert "PSA" in texts                                   # the FEEL expression has no unit
    labels, *_ = _with_thresholds([{"measure": "PSA", "operator": ">", "value": 10}], ["PSA > 10", "PSA <= 10"])
    assert labels == ["PSA"]


def test_a_unit_given_only_once_holds_for_the_measure():
    labels, rows, _ = _with_thresholds(
        [{"measure": "PSA", "operator": ">", "value": 10, "unit": "ng/mL"},
         {"measure": "PSA", "operator": "<", "value": 4}], ["PSA > 10", "PSA < 4"])
    assert labels == ["PSA (ng/mL)"] and rows == [["> 10"], ["< 4"]]


def test_one_measure_in_different_units_is_not_mixed_up():
    labels, rows, _ = _with_thresholds(
        [{"measure": "duration", "operator": "<", "value": 3, "unit": "weeks"},
         {"measure": "duration", "operator": ">=", "value": 3, "unit": "months"}],
        ["duration < 3 weeks", "duration >= 3 months"])
    assert labels == ["duration weeks", "duration months"]
    assert rows == [["< 3", "-"], ["-", ">= 3"]]


def test_business_rule_task_links_to_generated_decision():
    model = BpmnCompiler().compile(xor_threshold())
    brt = next(n for n in model.graph.nodes if n.kind == "businessRuleTask")
    decision_ids = {d.id for d in model.graph.decisions}
    assert brt.dmn_ref in decision_ids
    # ...and the link is serialized in the BPMN extensionElements.
    assert brt.dmn_ref in model.bpmn_xml
