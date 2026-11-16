"""Small HTTP adapters; no SDK, credential files or parent-project imports required."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from importlib.resources import files
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .evaluate import declarations
from .models import GeneratedSpec, Method


@dataclass
class Reply:
    text: str
    model: str
    input_tokens: int | None = None
    output_tokens: int | None = None
    usage: dict = field(default_factory=dict)
    stop_reason: str = ""
    error: str | None = None
    request_id: str | None = None


class Provider(Protocol):
    name: str
    model: str

    def complete(self, *, system: str, prompt: str, method: Method, case_id: str,
                 max_tokens: int, json_mode: str) -> Reply: ...


class FixtureProvider:
    """Known-good outputs for plumbing checks; never evidence about LLM performance."""

    name = "fixture"
    model = "golden-fixtures"

    def complete(self, *, method: Method, case_id: str, **_) -> Reply:
        path = files("eflint_compare") / "data" / "references" / f"{case_id}.eflint"
        source = path.read_text(encoding="utf-8")
        text = source if method == "direct" else GeneratedSpec.from_spec(declarations(source)).model_dump_json(indent=2)
        return Reply(text=text, model=self.model, stop_reason="fixture")


class APIProvider:
    def __init__(self, name: str, model: str, *, base_url: str | None = None,
                 temperature: float | None = None, timeout: float = 120):
        self.name, self.model = name, model
        self.temperature, self.timeout = temperature, timeout
        env = "OPENAI_API_KEY" if name == "openai" else "ANTHROPIC_API_KEY"
        self._key = os.environ.get(env)
        if not self._key:
            raise ValueError(f"{env} is required for live runs")
        self.base_url = (base_url or ("https://api.openai.com/v1" if name == "openai"
                                     else "https://api.anthropic.com/v1")).rstrip("/")

    def complete(self, *, system: str, prompt: str, method: Method, case_id: str,
                 max_tokens: int, json_mode: str) -> Reply:
        use_tool = method == "json" and json_mode == "tool"
        schema = GeneratedSpec.model_json_schema()
        tool = {"name": "emit_spec", "description": "Return the eFLINT declarations as structured fields."}
        body = {"model": self.model}
        headers = {"Content-Type": "application/json"}
        if self.temperature is not None:
            body["temperature"] = self.temperature
        if self.name == "openai":
            endpoint = "/chat/completions"
            headers["Authorization"] = f"Bearer {self._key}"
            body.update(max_completion_tokens=max_tokens, messages=[
                {"role": "system", "content": system}, {"role": "user", "content": prompt}])
            if use_tool:
                body.update(tools=[{"type": "function", "function": {**tool, "parameters": schema, "strict": True}}],
                            tool_choice={"type": "function", "function": {"name": "emit_spec"}},
                            parallel_tool_calls=False)
        else:
            endpoint = "/messages"
            headers.update({"x-api-key": self._key, "anthropic-version": "2023-06-01"})
            body.update(max_tokens=max_tokens, system=system, messages=[{"role": "user", "content": prompt}])
            if use_tool:
                body.update(tools=[{**tool, "input_schema": schema}],
                            tool_choice={"type": "tool", "name": "emit_spec", "disable_parallel_tool_use": True})
        request = Request(self.base_url + endpoint, data=json.dumps(body).encode(), headers=headers, method="POST")
        try:
            with urlopen(request, timeout=self.timeout) as response:
                data = json.load(response)
                request_id = response.headers.get("x-request-id") or response.headers.get("request-id")
        except HTTPError as exc:
            # Do not persist headers or provider error bodies, which can echo request data.
            raise RuntimeError(f"{self.name} HTTP {exc.code}: {exc.reason}") from None
        except (URLError, TimeoutError) as exc:
            raise RuntimeError(f"{self.name} network request failed ({type(exc).__name__})") from None
        reply = self._decode(data, use_tool=use_tool)
        reply.request_id = request_id
        return reply

    def _decode(self, data: dict, *, use_tool: bool) -> Reply:
        usage = data.get("usage") or {}
        if self.name == "openai":
            choice = data["choices"][0]
            message = choice["message"]
            calls = message.get("tool_calls") or []
            text = (calls[0]["function"]["arguments"] if calls else "") if use_tool else message.get("content") or ""
            stop = choice.get("finish_reason", "")
            error = ("output truncated by token limit" if stop == "length" else
                     "provider refused output" if message.get("refusal") or stop == "content_filter" else
                     "response contained no requested output" if not text else None)
            return Reply(text, data.get("model", self.model), usage.get("prompt_tokens"),
                         usage.get("completion_tokens"), usage, stop, error)
        blocks = data.get("content", [])
        tools = [b for b in blocks if b.get("type") == "tool_use" and b.get("name") == "emit_spec"]
        text = (json.dumps(tools[0]["input"]) if tools else "") if use_tool else "".join(
            b["text"] for b in blocks if b.get("type") == "text")
        stop = data.get("stop_reason", "")
        error = ("output truncated by token limit" if stop == "max_tokens" else
                 "provider refused output" if stop == "refusal" else
                 "response contained no requested output" if not text else None)
        input_tokens = None if "input_tokens" not in usage else sum(
            usage.get(key) or 0 for key in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        return Reply(text, data.get("model", self.model), input_tokens, usage.get("output_tokens"), usage, stop, error)
