"""Standalone HTTP service for the ontology mapping agent (the shared agent contract).

    uvicorn agents.ontology_mapper.service:app --port 8600
"""
from __future__ import annotations

import os

from agents.contract.service import make_agent_app, serve

from .agent import OntologyMapperHandler

_handler = OntologyMapperHandler()
app = make_agent_app("ontology_mapper agent", lambda: _handler)


def main() -> None:  # pragma: no cover - manual entrypoint
    serve(app, int(os.getenv("ONTOLOGY_MAPPER_PORT", "8600")))


if __name__ == "__main__":  # pragma: no cover
    main()
