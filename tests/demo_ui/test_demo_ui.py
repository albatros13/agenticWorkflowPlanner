"""The demo apps share one style (demo_ui), which stays independent of the agents."""
from __future__ import annotations

import ast
import importlib
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import demo_ui

REPO = Path(__file__).resolve().parents[2]
PAGES = sorted(REPO.glob("agents/*/demo/static/index.html"))
CSS = (demo_ui.STATIC_DIR / "demo-ui.css").read_text(encoding="utf-8")
# What a page must not style itself: the shared look of buttons, notifications and badges.
SHARED = re.compile(r"^\s*(?:body|button|\.primary|\.secondary|\.danger|\.notice|\.err|\.badge\.\w+|\.card)\s*[{,.:]", re.M)


def _agent(page: Path) -> str:
    return page.parents[2].name


def test_there_are_demos_to_check():
    assert {_agent(p) for p in PAGES} >= {"text_to_bpmn", "text_to_eflint", "eflint_verifier",
                                          "regulatory_docs", "petri_net_generator", "petriflow_generator"}


@pytest.mark.parametrize("page", PAGES, ids=_agent)
def test_demo_serves_and_uses_the_shared_style(page):
    if _agent(page) == "petri_net_generator":
        pytest.importorskip("pm4py", reason="PM4Py is not installed")
    client = TestClient(importlib.import_module(f"agents.{_agent(page)}.demo.main").app)
    html = client.get("/").text
    for asset, kind in (("demo-ui.css", "text/css"), ("demo-ui.js", "javascript")):
        assert f'"/demo-ui/{asset}"' in html
        resp = client.get(f"/demo-ui/{asset}")
        assert resp.status_code == 200 and kind in resp.headers["content-type"]
        assert resp.headers["cache-control"] == "no-cache"
    style = re.search(r"<style>(.*?)</style>", html, re.S).group(1)
    assert not SHARED.findall(style)


@pytest.mark.parametrize("page", PAGES, ids=_agent)
def test_demo_uses_known_notification_kinds_and_colours(page):
    html = page.read_text(encoding="utf-8")
    kinds = set(re.findall(r"""(?:say|notify|notice|showVec|showUpload)\(.*['"`]?, ['"](\w+)['"]\)""", html))
    assert kinds and kinds <= {"info", "success", "warning", "error", "busy"}
    defined = set(re.findall(r"(--[\w-]+)\s*:", CSS + html))
    used = {v for v in re.findall(r"var\((--[\w-]+)", CSS + html) if not v.endswith("-")}
    assert used <= defined, used - defined


def test_demo_ui_does_not_depend_on_the_agents():
    for path in demo_ui.STATIC_DIR.parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else (
                [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            assert not [n for n in names if n.split(".")[0] in ("agents", "api")]
