from __future__ import annotations

import io
import json
from urllib.error import HTTPError

import pytest

from eflint_compare.models import GeneratedSpec, load_cases
from eflint_compare.prompts import draft_prompt
from eflint_compare.providers import APIProvider


class HTTPResponse(io.StringIO):
    headers = {"x-request-id": "test-request"}


@pytest.mark.parametrize("name,env", [("openai", "OPENAI_API_KEY"), ("anthropic", "ANTHROPIC_API_KEY")])
@pytest.mark.parametrize("method,json_mode", [("json", "tool"), ("json", "text"), ("direct", "tool")])
def test_provider_requests_use_tools_only_for_structured_arm(monkeypatch, name, env, method, json_mode):
    monkeypatch.setenv(env, "test-only-secret")
    sent = []
    use_tool = method == "json" and json_mode == "tool"
    payload = {"facts": [], "duties": [], "acts": []}
    if name == "openai":
        message = {"tool_calls": [{"function": {"arguments": json.dumps(payload)}}]} if use_tool else {"content": "raw"}
        data = {"model": "resolved-model", "choices": [{"finish_reason": "stop", "message": message}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 30}}}
    else:
        content = [{"type": "tool_use", "name": "emit_spec", "input": payload}] if use_tool else [{"type": "text", "text": "raw"}]
        data = {"model": "resolved-model", "stop_reason": "end_turn", "content": content,
                "usage": {"input_tokens": 70, "cache_read_input_tokens": 20, "cache_creation_input_tokens": 10, "output_tokens": 20}}

    def fake_open(request, timeout):
        sent.append(json.loads(request.data))
        assert timeout == 120
        return HTTPResponse(json.dumps(data))

    monkeypatch.setattr("eflint_compare.providers.urlopen", fake_open)
    provider = APIProvider(name, "requested-model")
    reply = provider.complete(system="system", prompt="prompt", method=method, case_id="case", max_tokens=200, json_mode=json_mode)
    assert ("tools" in sent[0]) == use_tool
    assert "temperature" not in sent[0]
    assert reply.input_tokens == 100 and reply.output_tokens == 20
    assert reply.model == "resolved-model" and reply.request_id == "test-request"
    assert reply.error is None
    if use_tool:
        assert json.loads(reply.text) == payload


def test_openai_schema_has_no_optional_object_keys():
    def visit(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert node.get("additionalProperties") is False
                assert set(node["required"]) == set(node["properties"])
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for value in node:
                visit(value)
    visit(GeneratedSpec.model_json_schema())


def test_text_json_mode_supplies_valid_json_schema():
    prompt = draft_prompt(load_cases()[0], "json", json_mode="text")
    assert json.loads(prompt.split("JSON SCHEMA:\n")[1]) == GeneratedSpec.model_json_schema()


def test_missing_credentials_fail_before_network(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        APIProvider("openai", "test")


def test_api_errors_do_not_echo_credentials_or_body(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-only-secret")
    def reject(request, timeout):
        raise HTTPError(request.full_url, 429, "Too Many Requests", {}, io.BytesIO(b"sensitive provider body"))
    monkeypatch.setattr("eflint_compare.providers.urlopen", reject)
    with pytest.raises(RuntimeError, match="HTTP 429") as exc:
        APIProvider("openai", "test").complete(system="", prompt="", method="direct", case_id="case", max_tokens=10, json_mode="tool")
    assert "test-only-secret" not in str(exc.value) and "sensitive" not in str(exc.value)
