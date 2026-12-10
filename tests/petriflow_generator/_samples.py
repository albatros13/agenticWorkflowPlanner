from ..petri_net_generator._samples import AND, MINIMAL, XOR, bpmn, flow

__all__ = ["AND", "DEADLOCK", "LOOP", "MINIMAL", "XOR", "bpmn", "flow", "lanes", "xor"]


def lanes(**members: str) -> str:
    """``lanes(Doctor="A B")``: a lane with the steps A and B."""
    return "<laneSet id='ls'>" + "".join(
        f"<lane id='l{i}' name='{name}'>" + "".join(f"<flowNodeRef>{m}</flowNodeRef>" for m in ids.split()) + "</lane>"
        for i, (name, ids) in enumerate(members.items())) + "</laneSet>"


def xor(lane_set: str = "", yes: str = "yes", no: str = "no") -> str:
    """Work, then a decision between A and B with conditions."""
    return bpmn(lane_set + '<startEvent id="S"/><task id="W" name="Work"/><exclusiveGateway id="G" name="Good?"/>'
                '<task id="A" name="Accept"/><task id="B" name="Reject"/><endEvent id="E"/>' + flow("f1", "S", "W") + flow("f2", "W", "G")
                + f'<sequenceFlow id="y" sourceRef="G" targetRef="A" name="{yes}"/><sequenceFlow id="n" sourceRef="G" targetRef="B" name="{no}"/>'
                + flow("f3", "A", "E") + flow("f4", "B", "E"))


# A parallel join of two alternatives.
DEADLOCK = XOR.replace('<exclusiveGateway id="G2"/>', '<parallelGateway id="G2" name="Both"/>')
LOOP = bpmn('<startEvent id="S"/><exclusiveGateway id="M"/><task id="A" name="Try"/><exclusiveGateway id="G" name="Done?"/><endEvent id="E"/>'
            + flow("f1", "S", "M") + flow("f2", "M", "A") + flow("f3", "A", "G") + flow("f4", "G", "M") + flow("f5", "G", "E"))
