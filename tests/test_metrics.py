from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from policybound.metrics import Metrics, ObservedLLM, percentile
from policybound.providers import FakeLLM, ModelError, Usage, call, say
from policybound.server import create_app

KEY = "staff-key"
AUTH = {"Authorization": f"Bearer {KEY}"}


def test_percentile_is_a_value_that_happened():
    assert percentile([], 0.95) is None
    assert percentile([3.0], 0.95) == 3.0
    values = [float(i) for i in range(1, 21)]
    assert (percentile(values, 0.5), percentile(values, 0.95)) == (10.0, 19.0)


def test_only_the_asked_days_count(tmp_path):
    now = [datetime(2026, 12, 20, 12, tzinfo=UTC)]
    m = Metrics(tmp_path / "m.db", now=lambda: now[0])
    m.call("x", "ok", 9.0, Usage(cost_usd=0.5), "old")
    now[0] = datetime(2026, 12, 28, 12, tzinfo=UTC)
    m.call("x", "ok", 1.0, Usage(cost_usd=0.25, input_tokens=100, cached_tokens=40), "new")
    week = m.summary(7)
    assert (week["model_calls"], week["cost_usd"], week["cached_share"]) == (1, 0.25, 0.4)
    assert [d["day"] for d in m.summary(9)["per_day"]] == ["2026-12-28", "2026-12-20"]


def test_a_failed_call_is_recorded_and_still_raised(tmp_path):
    def fail(messages):
        raise ModelError("no answer")

    m = Metrics(tmp_path / "m.db")
    with pytest.raises(ModelError):
        ObservedLLM(FakeLLM(respond=fail), m).chat([])
    s = m.summary()
    assert s["failed_calls"] == 1 and s["errors"] == {"ModelError": 1} and s["call_p95_seconds"] is None


def test_a_chat_shows_up_for_staff_only(store):
    llm = FakeLLM(script=[call("lookup_order", order_id="ORD-20101"), say("Please verify first."), say("Hello.")])
    client = TestClient(create_app(store, llm_factory=lambda: llm, admin_key=KEY))
    chat = client.post("/api/chat", json={"message": "where is ORD-20101, rohan.mehta@example.com"}).json()
    client.post("/api/chat", json={"message": "hi", "conversation_id": chat["conversation_id"]})
    for path in ("/api/admin/metrics", "/metrics"):
        assert client.get(path).status_code == 401
    s = client.get("/api/admin/metrics", headers=AUTH).json()
    assert (s["conversations"], s["messages"], s["model_calls"], s["failed_calls"]) == (1, 2, 3, 0)
    assert s["refusals"] == {"not_verified": 1}
    text = client.get("/metrics", headers=AUTH).text
    assert 'policybound_model_calls_total{model="fake",outcome="ok"} 3' in text
    assert 'policybound_tool_refusals_total{rule="not_verified"} 1' in text
    assert 'policybound_model_call_seconds_bucket{le="+Inf"} 3' in text
    # numbers only: nothing the customer wrote
    raw = store.path.with_name("metrics.db").read_bytes()
    assert b"rohan" not in raw and b"ORD-20101" not in raw
