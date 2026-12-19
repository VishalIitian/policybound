from types import SimpleNamespace as NS

import pytest

from policybound.providers import (
    BadJsonError,
    FastRouterLLM,
    ModelError,
    Usage,
    to_fastrouter_id,
    uncached_cost,
    with_cache_breakpoints,
)


class FakeCompletions:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        return self.response


def response(content="Hello", tool_calls=None, provider="anthropic"):
    usage = NS(prompt_tokens=4000, completion_tokens=50, cost=0.0007, provider=provider,
               prompt_tokens_details=NS(cached_tokens=3000, cache_write_tokens=900))
    return NS(choices=[NS(message=NS(content=content, tool_calls=tool_calls), finish_reason="stop")], usage=usage)


def client_for(resp):
    completions = FakeCompletions(resp)
    return NS(chat=NS(completions=completions)), completions


def test_model_ids():
    assert to_fastrouter_id("claude-haiku-5-5") == "anthropic/claude-haiku-5.5"
    assert to_fastrouter_id("anthropic/claude-opus-5.5") == "anthropic/claude-opus-5.5"


def test_cache_breakpoints_on_system_and_last_message_without_touching_the_input():
    messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "hi"},
                {"role": "assistant", "content": None, "tool_calls": []},
                {"role": "tool", "tool_call_id": "1", "content": '{"ok": true}'}]
    marked = with_cache_breakpoints(messages)
    assert marked[0]["content"] == [{"type": "text", "text": "rules", "cache_control": {"type": "ephemeral"}}]
    assert marked[-1]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert marked[1]["content"] == "hi"
    assert messages[0]["content"] == "rules"  # the conversation itself is unchanged


def test_fastrouter_request_and_usage(monkeypatch):
    monkeypatch.delenv("POLICYBOUND_BACKEND", raising=False)
    tool_call = NS(id="call_1", function=NS(name="lookup_order", arguments='{"order_id": "ORD-1"}'))
    client, completions = client_for(response(content=None, tool_calls=[tool_call]))
    llm = FastRouterLLM("claude-haiku-5-5", client=client)
    message, usage = llm.chat([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
                              tools=[{"type": "function"}])
    assert completions.kwargs["model"] == "anthropic/claude-haiku-5.5"
    assert completions.kwargs["extra_body"] == {"provider": {"order": ["anthropic"]}}
    assert completions.kwargs["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
    function = {"name": "lookup_order", "arguments": '{"order_id": "ORD-1"}'}
    assert message == {"role": "assistant", "content": None,
                       "tool_calls": [{"id": "call_1", "type": "function", "function": function}]}
    assert (usage.input_tokens, usage.cached_tokens, usage.cache_write_tokens, usage.cost_usd) == (4000, 3000, 900,
                                                                                                    0.0007)
    assert usage.backends == {"anthropic": 1}


def test_no_cache_and_no_backend(monkeypatch):
    client, completions = client_for(response())
    llm = FastRouterLLM("claude-haiku-5-5", client=client, backend="")
    llm.chat([{"role": "system", "content": "s"}, {"role": "user", "content": "u"}], cache=False)
    assert "extra_body" not in completions.kwargs
    assert completions.kwargs["messages"][0]["content"] == "s"


def test_json_answers():
    client, _ = client_for(response(content='```json\n{"message": "hi", "done": false}\n```'))
    data, _ = FastRouterLLM("claude-haiku-5-5", client=client).json([{"role": "user", "content": "x"}], {}, "turn")
    assert data == {"message": "hi", "done": False}
    client, _ = client_for(response(content="not json"))
    with pytest.raises(BadJsonError) as error:
        FastRouterLLM("claude-haiku-5-5", client=client).json([{"role": "user", "content": "x"}], {}, "turn")
    assert error.value.text == "not json" and error.value.usage.cost_usd == 0.0007


def test_missing_key(monkeypatch):
    monkeypatch.delenv("FASTROUTER_API_KEY", raising=False)
    with pytest.raises(ModelError, match="FASTROUTER_API_KEY"):
        FastRouterLLM()


def test_usage_adds_up():
    total = Usage(calls=1, input_tokens=10, cost_usd=0.5, backends={"a": 1}) + Usage(calls=2, input_tokens=5,
                                                                                    backends={"a": 1, "b": 1})
    assert (total.calls, total.input_tokens, total.cost_usd, total.backends) == (3, 15, 0.5, {"a": 2, "b": 1})


def test_uncached_cost():
    usage = Usage(input_tokens=1_000_000, output_tokens=100_000)
    assert uncached_cost("claude-haiku-5-5", usage) == pytest.approx(0.10 + 0.05)
    assert uncached_cost("some/other-model", usage) is None
