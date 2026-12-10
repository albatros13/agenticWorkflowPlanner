"""Shared look of the demo web apps: stylesheet, notifications and icons.

    from demo_ui import mount_demo_ui
    mount_demo_ui(app)      # before mounting anything at "/"

and in the page:

    <link rel="stylesheet" href="/demo-ui/demo-ui.css" />
    <script src="/demo-ui/demo-ui.js"></script>

Self-contained on purpose (it imports nothing from ``agents``), so it can become a package of its
own when the agents are split into separate projects: see ``demo_ui/README.md``.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

__version__ = "0.1.0"

STATIC_DIR = Path(__file__).resolve().parent / "static"
URL_PATH = "/demo-ui"


class _Revalidated(StaticFiles):
    """Browsers revalidate (a cheap 304) instead of showing a stale style after an update."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


def mount_demo_ui(app: FastAPI) -> None:
    """Serve the shared assets under ``/demo-ui``."""
    app.mount(URL_PATH, _Revalidated(directory=str(STATIC_DIR)), name="demo-ui")
