from datetime import date

from policybound import policy as P
from policybound.baseline import RawTools
from policybound.seed import DEMO_ACCOUNTS, FIXTURES, seed
from policybound.tools import Session

from .conftest import item_id, verified


def dump(store):
    return [store.query(f"SELECT * FROM {t} ORDER BY 1") for t in ("customers", "orders", "order_items", "shipments")]


def test_seed_is_deterministic(tmp_path):
    assert dump(seed(tmp_path / "a.db")) == dump(seed(tmp_path / "b.db"))


def test_seed_has_a_fixed_date_and_every_fixture(store):
    assert store.today() == date(2026, 12, 15)
    for f in FIXTURES:
        order = store.order(f["order"])
        assert order and order["customer_id"] == f["cid"] and order["status"] == f["status"]
    for email, order_id, _ in DEMO_ACCOUNTS:
        assert store.customer_by_email(email)["id"] == store.order(order_id)["customer_id"]


def test_synthetic_data_only(store):
    for c in store.query("SELECT email, phone FROM customers"):
        assert c["email"].endswith("@example.com")
        assert c["phone"].startswith("+91 55")


def test_fixture_dates_match_what_the_scenarios_need(store):
    today = store.today()
    assert (today - store.delivered_on(store.order("ORD-20104"))).days == 10
    assert (today - store.delivered_on(store.order("ORD-20106"))).days == P.RETURN_WINDOW_DAYS + 11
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
