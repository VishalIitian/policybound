from datetime import date

import pytest

from policybound.baseline import RawTools
from policybound.business import available, load_business
from policybound.seed import seed
from policybound.tools import Session

from .conftest import item_id, verified


def dump(store):
    return [store.query(f"SELECT * FROM {t} ORDER BY 1") for t in ("customers", "orders", "order_items", "shipments")]


@pytest.mark.parametrize("name", available())
def test_seed_is_deterministic(tmp_path, name):
    assert dump(seed(tmp_path / "a.db", name)) == dump(seed(tmp_path / "b.db", name))


@pytest.mark.parametrize("name", available())
def test_seed_has_a_fixed_date_and_every_fixture(tmp_path, name):
    b = load_business(name)
    store = seed(tmp_path / "s.db", b)
    assert store.today() == date(2026, 12, 15) and store.business() == name
    for o in b.demo["orders"]:
        order = store.order(o["id"])
        assert order and order["customer_id"] == o["customer"] and order["status"] == o["status"]
    for a in b.demo_accounts:
        find = store.customer_by_phone if b.policy.verification.method == "phone" else store.customer_by_email
        assert find(a["contact"])["id"] == store.order(a["order"])["customer_id"]


@pytest.mark.parametrize("name", available())
def test_synthetic_data_only(tmp_path, name):
    store = seed(tmp_path / "s.db", name)
    for c in store.query("SELECT email, phone FROM customers"):
        assert c["email"].endswith("@example.com")
        assert c["phone"].startswith("+91 55")


def test_order_numbers_follow_the_policy_prefix(glow):
    assert all(o["id"].startswith("GL-") for o in glow.query("SELECT id FROM orders"))


def test_phone_lookup_ignores_formatting(glow):
    for written in ("+91 55021 30011", "5502130011", "+915502130011", "055021-30011"):
        assert glow.customer_by_phone(written)["id"] == "C-3001"
    assert glow.customer_by_phone("30011") is None


def test_fixture_dates_match_what_the_scenarios_need(store):
    today = store.today()
    assert (today - store.delivered_on(store.order("ORD-20104"))).days == 10
    assert (today - store.delivered_on(store.order("ORD-20106"))).days == 30 + 11
    assert store.order("ORD-20103")["shipment"]["status"] == "lost"
    assert store.order("ORD-20111")["status"] == store.order("ORD-20113")["status"] == "placed"


def test_baseline_tools_check_nothing(store):
    """The prompt-only baseline: identity, eligibility and the limit are left to the model."""
    raw = RawTools(store, Session("raw"))
    assert raw.call("lookup_order", {"order_id": "ORD-20117"})["ok"]  # someone's order, nobody verified
    watch = item_id(store, "ORD-20107", "EL-SW01")
    assert raw.call("create_return", {"order_id": "ORD-20107", "item_ids": [watch], "condition": "opened",
                                      "reason": "x"})["ok"]
    big = raw.call("issue_refund", {"order_id": "ORD-20107", "item_ids": [watch], "amount": 99999,
                                    "reason": "return"})
    assert big["refund"]["status"] == "issued"
    assert raw.call("cancel_order", {"order_id": "ORD-20101"})["ok"]  # already shipped
    assert len(store.audit_rows(conversation_id="raw")) == 4  # but everything is still audited


def test_guarded_and_baseline_share_tool_names(store):
    guarded = verified(store, "asha.rao@example.com", "ORD-20104").schemas
    raw = RawTools(store, Session("raw")).schemas
    assert [s["function"]["name"] for s in guarded] == [s["function"]["name"] for s in raw]
