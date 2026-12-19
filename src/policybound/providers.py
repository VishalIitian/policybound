"""Model access behind one small interface.

- FastRouterLLM: Claude (or any model) through FastRouter, an OpenAI-compatible gateway, with the openai SDK.
  Responses carry the cost (`usage.cost`) and the cache counters this project measures.
- FakeLLM: scripted answers, so the agent, the server and the eval harness are tested without a network or a key.

Prompt caching: with `cache=True`, the request marks two cache breakpoints (Anthropic's `cache_control`, which
FastRouter passes through): the end of the system prompt, which covers the tool definitions before it, and the end
of the latest message, so each step of the agent loop reads the conversation so far from the cache instead of paying
for it again. Cached input costs a tenth of the normal price; writing the cache costs 1.25 times.

FastRouter spreads requests for a Claude model over several backends (Anthropic, Amazon Bedrock, Google Vertex),
and each keeps its own cache, so a conversation whose calls land on different backends keeps missing it. Asking for
one backend first (`provider.order`, fallbacks still allowed) fixes that; evals/caching.py measures the difference.
"""

from __future__ import annotations

import copy
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

FASTROUTER_BASE_URL = "https://go.fastrouter.ai/api/v1"
DEFAULT_MODEL = "claude-haiku-5-5"

# USD per million tokens: input, output, cache read, cache write. From FastRouter's /models, December 2026.
# Used only to compute what a run would have cost without caching; real costs come from the response.
PRICES = {
    "anthropic/claude-haiku-5.5": (0.10, 0.50, 0.01, 0.125),
    "anthropic/claude-sonnet-5.5": (2.0, 10.0, 0.10, 2.5),
    "anthropic/claude-opus-5.5": (4.0, 20.0, 0.20, 5.0),
}


class ModelError(RuntimeError):
    """The model gave no usable answer."""


class BadJsonError(ModelError):
    """A JSON answer was asked for and plain text came back (it happens through FastRouter now and then). Carries the
    text and the usage, so callers can still use the text and count the cost."""

    def __init__(self, message: str, text: str, usage: Usage):
        super().__init__(message)
        self.text = text
        self.usage = usage


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0  # all input tokens, cached ones included
    cached_tokens: int = 0  # read from the cache
    cache_write_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0
    backends: dict[str, int] = field(default_factory=dict)  # which backend served each call

    def __add__(self, other: Usage) -> Usage:
        backends = dict(self.backends)
        for k, v in other.backends.items():
            backends[k] = backends.get(k, 0) + v
        return Usage(*(getattr(self, f) + getattr(other, f) for f in self.__dataclass_fields__ if f != "backends"),
                     backends=backends)

    def to_dict(self) -> dict:
        return {f: getattr(self, f) for f in self.__dataclass_fields__}


class LLM(Protocol):
    model: str

    def chat(self, messages: list[dict], tools: list[dict] | None = None, cache: bool = True,
             max_tokens: int = 1024) -> tuple[dict, Usage]: ...

    def json(self, messages: list[dict], schema: dict, name: str, max_tokens: int = 1024) -> tuple[dict, Usage]: ...


def to_fastrouter_id(model: str) -> str:
    """claude-haiku-5-5 -> anthropic/claude-haiku-5.5 (ids that already name a vendor are kept)."""
    if "/" in model:
        return model
    m = re.fullmatch(r"(claude-[a-z]+)-([\d-]+)", model)
    return f"anthropic/{m.group(1)}-{m.group(2).replace('-', '.')}" if m else model


def short_name(model: str) -> str:
    """anthropic/claude-haiku-5.5 -> claude-haiku-5-5 (for file names)."""
    return model.split("/")[-1].replace(".", "-")


def with_cache_breakpoints(messages: list[dict]) -> list[dict]:
    """A copy of the messages with cache_control on the system prompt and on the last message."""
    out = copy.deepcopy(messages)
    targets = [m for m in out[:1] if m["role"] == "system"]
    if out and out[-1] is not (targets[0] if targets else None):
        targets.append(out[-1])
    for m in targets:
        content = m.get("content")
        if isinstance(content, str) and content:
            m["content"] = [{"type": "text", "text": content}]
        if isinstance(m.get("content"), list) and m["content"]:
            m["content"][-1]["cache_control"] = {"type": "ephemeral"}
    return out


def message_dict(message: Any) -> dict:
    """An SDK assistant message as a plain dict we can store and send back."""
    out: dict[str, Any] = {"role": "assistant", "content": message.content or ("" if not message.tool_calls else None)}
    if message.tool_calls:
        out["tool_calls"] = [{"id": c.id, "type": "function",
                              "function": {"name": c.function.name, "arguments": c.function.arguments or "{}"}}
                             for c in message.tool_calls]
    return out


def usage_of(response: Any, seconds: float) -> Usage:
    u = response.usage
    details = getattr(u, "prompt_tokens_details", None)
    return Usage(calls=1, input_tokens=getattr(u, "prompt_tokens", 0) or 0,
                 cached_tokens=getattr(details, "cached_tokens", 0) or 0,
                 cache_write_tokens=getattr(details, "cache_write_tokens", 0) or 0,
                 output_tokens=getattr(u, "completion_tokens", 0) or 0,
                 cost_usd=float(getattr(u, "cost", 0) or 0), seconds=seconds,
                 backends={str(getattr(u, "provider", None) or "unknown"): 1})


def uncached_cost(model: str, usage: Usage) -> float | None:
    """What the same tokens would have cost with no caching at all."""
    price = PRICES.get(to_fastrouter_id(model))
    if price is None:
        return None
    return (usage.input_tokens * price[0] + usage.output_tokens * price[1]) / 1e6


class FastRouterLLM:
    """`backend`: the FastRouter backend to ask for first ("anthropic" by default for Claude models; "" for none).
    Set POLICYBOUND_BACKEND to change the default."""

    def __init__(self, model: str | None = None, api_key: str | None = None, client: Any = None,
                 backend: str | None = None):
        key = api_key or os.environ.get("FASTROUTER_API_KEY")
        if client is None:
            if not key:
                raise ModelError("FASTROUTER_API_KEY is not set")
            from openai import OpenAI

            client = OpenAI(api_key=key, timeout=120, max_retries=3,
                            base_url=os.environ.get("FASTROUTER_BASE_URL", FASTROUTER_BASE_URL))
        self.client = client
        self.model = to_fastrouter_id(model or os.environ.get("POLICYBOUND_MODEL", DEFAULT_MODEL))
        if backend is None:
            backend = os.environ.get("POLICYBOUND_BACKEND", "anthropic" if self.model.startswith("anthropic/") else "")
        self.backend = backend

    def _extra(self) -> dict:
        return {"extra_body": {"provider": {"order": [self.backend]}}} if self.backend else {}

    def chat(self, messages: list[dict], tools: list[dict] | None = None, cache: bool = True,
             max_tokens: int = 1024) -> tuple[dict, Usage]:
        kwargs: dict[str, Any] = {"tools": tools, **self._extra()} if tools else self._extra()
        start = time.monotonic()
        response = self.client.chat.completions.create(
            model=self.model, max_tokens=max_tokens,
            messages=with_cache_breakpoints(messages) if cache else messages, **kwargs)
        if not response.choices:
            raise ModelError("the model returned no answer")
        return message_dict(response.choices[0].message), usage_of(response, time.monotonic() - start)

    def json(self, messages: list[dict], schema: dict, name: str, max_tokens: int = 1024) -> tuple[dict, Usage]:
        start = time.monotonic()
        response = self.client.chat.completions.create(
            model=self.model, max_tokens=max_tokens, messages=messages, **self._extra(),
            response_format={"type": "json_schema", "json_schema": {"name": name, "strict": True, "schema": schema}})
        usage = usage_of(response, time.monotonic() - start)
        text = (response.choices[0].message.content or "").strip()
        if text.startswith("```"):
            text = text.strip("`").removeprefix("json").strip()
        try:
            data = json.loads(text)
        except json.JSONDecodeError as e:
            raise BadJsonError(f"the answer is not JSON: {text[:200]}", text, usage) from e
        if not isinstance(data, dict):
            raise BadJsonError("the answer is not a JSON object", text, usage)
        return data, usage


# --------------------------------------------------------------------------- tests and demos


def say(text: str) -> dict:
    """A scripted assistant reply."""
    return {"role": "assistant", "content": text}


def call(name: str, **args: Any) -> dict:
    """A scripted assistant tool call."""
    call.n += 1
    return {"role": "assistant", "content": None, "tool_calls": [
        {"id": f"call_{call.n}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


call.n = 0


@dataclass
class FakeLLM:
    """Answers from a queue of scripted assistant messages, or from `respond(messages)`. Records every request."""

    script: list[dict] = field(default_factory=list)
    respond: Callable[[list[dict]], dict] | None = None
    model: str = "fake"
    requests: list[dict] = field(default_factory=list)

    def chat(self, messages: list[dict], tools: list[dict] | None = None, cache: bool = True,
             max_tokens: int = 1024) -> tuple[dict, Usage]:
        self.requests.append({"messages": copy.deepcopy(messages), "tools": tools, "cache": cache})
        answer = self.respond(messages) if self.respond else self.script.pop(0)
        return copy.deepcopy(answer), Usage(calls=1, input_tokens=100, output_tokens=10)

    def json(self, messages: list[dict], schema: dict, name: str, max_tokens: int = 1024) -> tuple[dict, Usage]:
        self.requests.append({"messages": copy.deepcopy(messages), "schema": name})
        answer = self.respond(messages) if self.respond else self.script.pop(0)
        return copy.deepcopy(answer), Usage(calls=1, input_tokens=100, output_tokens=10)
