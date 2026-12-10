"""Checks before generation: the text itself, the LLM precheck and the output token limit (offline)."""
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import agents.text_to_bpmn.demo.main as api
from agents.text_to_bpmn.pipeline.config import Settings
from agents.text_to_bpmn.pipeline.llm.mock import ScriptedLLMProvider
from agents.text_to_bpmn.pipeline.precheck import MAX_CHARS, check_text

from .test_api import TEXT, _provider


@pytest.mark.parametrize("text, message", [
    ("Too short.", "too little text"),
    ("%PDF-1.4 \n" + "stream of things " * 20, "raw content of a PDF"),
    ("\x01\x02\ufffd\ufffdabcde " * 50, "not readable"),
    ("12.5 | 33 % ### a " * 50, "not readable"),
    ("word " * (MAX_CHARS // 4), "too long"),
])
def test_unusable_text(text, message):
    assert message in check_text(text, 16000).errors[0]


@pytest.mark.parametrize("text", [TEXT, "Ο υπάλληλος ελέγχει το απόθεμα και μετά στέλνει.", "店员先检查库存,然后通知客户,最后把订单发送到仓库并确认发货日期。"])
def test_usable_text(text):
    check = check_text(text, 16000)
    assert check.errors == check.warnings == []


def test_long_text_warns_about_the_limit():
    text = "The clerk checks stock. " * 400
    assert "4,096" in check_text(text, 4096).warnings[0] and check_text(text, 4096).errors == []
    assert check_text(text, 16000).warnings == []


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNS_DIR", str(tmp_path))
    return TestClient(api.app)


def test_generate_passes_the_limit_to_every_call(client, monkeypatch):
    seen = []

    class Provider(ScriptedLLMProvider):
        def generate_json(self, **kwargs):
            seen.append(kwargs["max_tokens"])
            return inner.generate_json(**kwargs)

    inner = _provider()
    monkeypatch.setattr(api, "_select_provider", lambda settings: Provider())
    assert client.post("/api/generate", json={"text": TEXT, "max_tokens": 32000}).status_code == 200
    assert client.post("/api/generate", json={"text": TEXT}).status_code == 200
    default = client.get("/api/settings").json()["max_tokens"]
    assert seen == [32000, 32000, default, default]


@pytest.mark.parametrize("limit", [0, 100, 1_000_000])
def test_limit_out_of_range(client, limit):
    assert client.post("/api/generate", json={"text": TEXT, "max_tokens": limit}).status_code == 422


def test_default_limit_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("TEXT_TO_BPMN_MAX_OUTPUT_TOKENS", "9000")
    assert Settings.from_env().max_tokens == 9000


def test_unusable_text_never_reaches_the_llm(client, monkeypatch):
    def fail(settings):
        raise AssertionError("no provider expected")
    monkeypatch.setattr(api, "_select_provider", fail)
    for url in ("/api/generate", "/api/precheck"):
        resp = client.post(url, json={"text": "Hi."})
        assert resp.status_code == 422 and "too little text" in resp.json()["detail"]


@pytest.mark.parametrize("answer", [True, False])
def test_precheck(client, monkeypatch, answer):
    provider = ScriptedLLMProvider({"process_precheck": {"is_process": answer, "reason": "Because."}})
    monkeypatch.setattr(api, "_select_provider", lambda settings: provider)
    resp = client.post("/api/precheck", json={"text": TEXT})
    assert resp.status_code == 200 and resp.json() == {"is_process": answer, "reason": "Because."}
    assert TEXT in provider.calls[-1].prompt


@pytest.mark.parametrize("responses", [{}, {"process_precheck": {"reason": "Hm."}}])
def test_failed_precheck_is_an_error(client, monkeypatch, responses):
    monkeypatch.setattr(api, "_select_provider", lambda settings: ScriptedLLMProvider(responses))
    assert client.post("/api/precheck", json={"text": TEXT}).status_code == 502


@pytest.mark.parametrize("limit, streamed", [(4096, False), (16000, True)])
def test_anthropic_streams_large_answers(monkeypatch, limit, streamed):
    module = pytest.importorskip("api.anthropic_client")
    used = []
    message = SimpleNamespace(stop_reason="tool_use", content=[SimpleNamespace(type="tool_use", input={"ok": True})])

    class Stream:
        def __enter__(self): return SimpleNamespace(get_final_message=lambda: message)
        def __exit__(self, *exc): return False

    messages = SimpleNamespace(create=lambda **kw: used.append(False) or message,
                               stream=lambda **kw: used.append(True) or Stream())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(module, "_client", lambda key: SimpleNamespace(messages=messages))
    data, _, _ = module.ask_anthropic_structured(task="t", system="s", prompt="p", schema={}, max_tokens=limit, model="m")
    assert data == {"ok": True} and used == [streamed]
