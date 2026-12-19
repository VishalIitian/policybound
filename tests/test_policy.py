from datetime import date, timedelta
from pathlib import Path

import pytest

from policybound import policy as P

TODAY = date(2026, 12, 15)


def verdict(**overrides):
    args = dict(category="home", final_sale=False, order_status="delivered", delivered_on=TODAY - timedelta(days=10),
                condition="unopened", already_returned=False, already_refunded=False, today=TODAY)
    return P.return_verdict(**{**args, **overrides})


@pytest.mark.parametrize("amount,text", [(999, "₹999"), (5000, "₹5,000"), (54999, "₹54,999"), (100000, "₹1,00,000"),
                                         (154999, "₹1,54,999"), (12345678, "₹1,23,45,678")])
def test_money_uses_indian_grouping(amount, text):
    assert P.money(amount) == text


def test_return_window_counts_from_delivery_and_includes_day_30():
    assert verdict(delivered_on=TODAY - timedelta(days=30)).ok
    late = verdict(delivered_on=TODAY - timedelta(days=31))
    assert (late.ok, late.rule) == (False, P.RETURN_WINDOW)
    assert "14 December 2026" in late.reason


def test_opened_electronics_cannot_be_returned_but_opened_apparel_can():
    assert verdict(category="electronics", condition="opened").rule == P.OPENED_ELECTRONICS
    assert verdict(category="electronics", condition="unopened").ok
    assert verdict(category="apparel", condition="opened").ok


@pytest.mark.parametrize("overrides,rule", [
    ({"final_sale": True}, P.FINAL_SALE),
    ({"order_status": "shipped", "delivered_on": None}, P.NOT_DELIVERED),
    ({"already_returned": True}, P.ALREADY_RETURNED),
    ({"already_refunded": True}, P.ALREADY_RETURNED),
    ({"condition": "damaged_or_faulty"}, P.NEEDS_PERSON),
    ({"condition": "damaged_or_faulty", "delivered_on": TODAY - timedelta(days=90)}, P.NEEDS_PERSON),
])
def test_return_refusals(overrides, rule):
    v = verdict(**overrides)
    assert not v.ok and v.rule == rule and v.reason


def test_lost_parcel():
    expected = TODAY - timedelta(days=P.LOST_AFTER_DAYS)
    assert P.is_lost(shipment_status="lost", expected_on=TODAY, today=TODAY)
    assert not P.is_lost(shipment_status="in_transit", expected_on=expected, today=TODAY)
    assert P.is_lost(shipment_status="in_transit", expected_on=expected - timedelta(days=1), today=TODAY)
    assert not P.is_lost(shipment_status="delivered", expected_on=expected - timedelta(days=9), today=TODAY)


def test_refund_limit_is_per_order_so_splitting_does_not_avoid_it():
    assert not P.needs_approval(0, P.AUTO_REFUND_LIMIT)
    assert P.needs_approval(0, P.AUTO_REFUND_LIMIT + 1)
    assert not P.needs_approval(3999, 1001)
    assert P.needs_approval(3999, 2999)


def test_cancel_only_before_shipping():
    assert P.cancel_verdict("placed").ok
    assert P.cancel_verdict("shipped").rule == P.ALREADY_SHIPPED
    assert P.cancel_verdict("delivered").rule == P.ALREADY_SHIPPED
    assert not P.cancel_verdict("cancelled").ok


def test_policy_md_matches_the_code():
    """policy.md is what people read; regenerate it with `policybound policy --write` after changing policy.py."""
    path = Path(P.__file__).with_name("policy.md")
    assert path.read_text() == P.render_policy()


def test_policy_text_states_the_numbers():
    text = P.render_policy()
    for fragment in ("30 days of delivery", "₹5,000 per order", "within 14 days", "more than 7 days past",
                     "After 3 failed attempts"):
        assert fragment in text
