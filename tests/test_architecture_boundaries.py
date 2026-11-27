"""Dependencies point one way: the coordinator may know about agents, agents never about it."""
import ast
from pathlib import Path

AGENTS = Path(__file__).resolve().parents[1] / 'agents'


def _imports_in(source, package):
    """Absolute names of what ``source`` (a module in ``package``) imports.

    Relative imports are resolved against the package, and ``from a import b`` also yields
    ``a.b``, since ``b`` may be a submodule (``from agents import coordinator``)."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            base = package[:len(package) - node.level + 1] if node.level else ()
            module = '.'.join((*base, *(node.module.split('.') if node.module else ())))
            if module:
                yield node.lineno, module
            for alias in node.names:
                yield node.lineno, f'{module}.{alias.name}' if module else alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name


def _imports(path):
    package = path.relative_to(AGENTS.parent).parts[:-1]  # a module's, or an __init__'s own, package
    return _imports_in(path.read_text(encoding='utf-8'), package)


def _imports_coordinator(module):
    return module == 'agents.coordinator' or module.startswith('agents.coordinator.')


def test_no_module_outside_the_coordinator_imports_it():
    violations = [f'{path.relative_to(AGENTS.parent)}:{line}: {module}'
                  for path in AGENTS.rglob('*.py') if 'coordinator' not in path.relative_to(AGENTS).parts[:1]
                  for line, module in _imports(path)
                  if _imports_coordinator(module)]
    assert not violations, '\n'.join(violations)


def test_coordinator_uses_no_authoring_agent_internals():
    """Only the factory wires the authoring agents; their fingerprints, models and renderers stay theirs."""
    coordinator = AGENTS / 'coordinator'
    violations = [f'{path.relative_to(AGENTS.parent)}:{line}: {module}'
                  for path in coordinator.rglob('*.py') if path != coordinator / 'factory.py'
                  for line, module in _imports(path)
                  if module.split('.')[:2] in (['agents', 'qualification_proposer'], ['agents', 'eflint_property_author'])]
    assert not violations, '\n'.join(violations)


def test_relative_and_aliased_imports_are_resolved():
    # Second review: the guard must not be bypassed by spelling the import differently.
    package = ('agents', 'qualification_proposer')
    for source in ('from ..coordinator import handoff', 'from .. import coordinator',
                   'from agents import coordinator', 'import agents.coordinator.handoff as H',
                   'from agents.coordinator.handoff import ModelHandoff'):
        assert any(_imports_coordinator(module) for _, module in _imports_in(source, package)), source
    for source in ('from . import agent', 'from .agent import QualificationProposer',
                   'from agents.contract import AgentRequest', 'from ..contract import AgentResult'):
        assert not any(_imports_coordinator(module) for _, module in _imports_in(source, package)), source
