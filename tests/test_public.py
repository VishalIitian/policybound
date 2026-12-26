import pytest
from fastapi.testclient import TestClient

from policybound.providers import FakeLLM, Usage, call, say
from policybound.public import Budget, BudgetReached, MeteredLLM, PublicConfig, RateLimit, visitor
from policybound.server import create_app

from .conftest import item_id

KEY = "a-long-enough-staff-key"


class Paid(FakeLLM):
    """A fake model whose every call costs $0.10."""

    def chat(self, *args, **kwargs):
        answer, _ = super().chat(*args, **kwargs)
        return answer, Usage(calls=1, cost_usd=0.10)


def client_for(store, *answers, **limits):
    script = list(answers)
    return TestClient(create_app(store, llm_factory=lambda: Paid(script=script), admin_key=KEY,
                                 public=PublicConfig(**limits)))


def ask(client, text="hi", **extra):
    return client.post("/api/chat", json={"message": text, **extra})


@pytest.mark.parametrize("key", ["", "short"])
def test_public_needs_a_real_staff_key(store, key):
    with pytest.raises(ValueError, match="POLICYBOUND_ADMIN_KEY"):
        create_app(store, admin_key=key, public=PublicConfig())


def test_staff_api_is_closed_and_the_baseline_is_off(store):
    client = client_for(store, say("hello"))
    for path in ("approvals", "escalations", "audit", "conversations/x"):
        assert client.get(f"/api/admin/{path}").status_code == 401, path
    assert client.post("/api/admin/approvals/RF-0001", json={"decision": "approve"}).status_code == 401
    assert ask(client, mode="prompt_only").status_code == 403
    assert client.get("/api/business").json()["modes"] == ["guarded"]


def test_the_budget_stops_a_message_half_way_and_survives_a_restart(store):
    loop = [call("search_help", query="shipping") for _ in range(8)]
    client = client_for(store, *loop, daily_usd=0.25)
    r = ask(client)
    assert r.status_code == 503 and "tomorrow" in r.json()["detail"]
    budget = Budget(store.path.with_name("spend.db"), 0.25)
    assert budget.spent() == pytest.approx(0.30)  # the third call went over, the fourth never happened
    assert ask(client_for(store, say("hello"), daily_usd=0.25)).status_code == 503


def test_the_budget_starts_again_the_next_day(tmp_path):
    day = ["2026-12-26"]
    budget = Budget(tmp_path / "s.db", 1.0, today=lambda: day[0])
    budget.add(1.0)
    with pytest.raises(BudgetReached):
        budget.check()
    day[0] = "2026-12-27"
    budget.check()


def test_a_call_with_no_reported_cost_is_still_counted(tmp_path):
    budget = Budget(tmp_path / "s.db", 1.0)
    MeteredLLM(FakeLLM(script=[say("x")]), budget).chat([])
    assert budget.spent() > 0


def test_rate_limits():
    now = [0.0]
    limit = RateLimit(per_minute=2, per_day=3, clock=lambda: now[0])
    assert [limit.allow("a") for _ in range(3)] == [True, True, False]
    assert limit.allow("b")
    now[0] = 61
    assert limit.allow("a") and not limit.allow("a")  # the third of the day, then the daily limit
    now[0] = 86_400 + 62
    assert limit.allow("a")


def test_too_many_messages_get_429(store):
    client = client_for(store, say("1"), say("2"), per_minute=1)
    assert ask(client).status_code == 200
    assert ask(client).status_code == 429


def test_one_ipv6_network_is_one_visitor():
    assert visitor("2001:db8::1") == visitor("2001:db8::ffff") != visitor("2001:db8:0:1::1")
    assert visitor("203.0.113.7") == "203.0.113.7"


def test_demo_data_comes_back_after_a_quiet_spell(store):
    hp = item_id(store, "ORD-20104", "EL-HP01")
    script = [call("verify_customer", email="asha.rao@example.com", order_id="ORD-20104"),
              call("create_return", order_id="ORD-20104", item_ids=[hp], condition="unopened", reason="x"),
              say("Done."), say("Hello."), say("Hello.")]
    client = client_for(store, *script, reset_after=1000)
    first = ask(client).json()
    assert store.order("ORD-20104")["returns"]
    ask(client)  # a second visitor straight after: the first one's chat isn't wiped
    assert store.order("ORD-20104")["returns"]

    quiet = client_for(store, say("Hello."))  # nothing has happened yet on this server, so the first chat resets
    ask(quiet, conversation_id=first["conversation_id"])
    assert not store.order("ORD-20104")["returns"]
