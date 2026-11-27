"""Coordinator command handlers for the agents that need dedicated review and chat flows.

A handler is composed into the Coordinator, never inherited by it. It receives the project
store, the hand-off area, the agent registry and the lifecycle machine explicitly, plus narrow
callbacks for the coordinator's shared project loading, replies, history, transitions and
safe saving around slow agent calls (``locked``, ``inputs_snapshot``, ``note``).
"""


class CommandHandler:
    def __init__(self, *, store, handoff, registry, machine, load, reply, no_project, record, apply,
                 note, locked, inputs_snapshot):
        self.store, self.handoff, self.registry, self.machine = store, handoff, registry, machine
        self._load, self._reply, self._no_project = load, reply, no_project
        self._record, self._apply, self._note = record, apply, note
        self._locked, self._inputs_snapshot = locked, inputs_snapshot
