"""Petriflow generator agent: BPMN XML -> Petriflow model (roles, forms and choices on a Petri net).

Only the handler is exported here; it loads lxml lazily, so registering the agent needs no extra.
"""
from .agent import PetriflowGeneratorHandler

__all__ = ["PetriflowGeneratorHandler"]
