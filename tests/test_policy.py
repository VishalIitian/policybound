from datetime import date, timedelta

import pytest

from policybound import policy as P
from policybound.business import available, load_business
from policybound.policy import Policy, PolicyError

TODAY = date(2026, 12, 15)
KITEBIRD = load_business("kitebird").policy
GLOWLEAF = load_business("glowleaf").policy


def verdict(policy: Policy = KITEBIRD, **overrides):
    args = dict(category="home", final_sale=False, order_status="delivered", delivered_on=TODAY - timedelta(days=5),
                condition="unopened", already_returned=False, already_refunded=False, today=TODAY)
    return policy.return_verdict(**{**args, **overrides})


@pytest.mark.parametrize("amount,text", [(999, "₹999"), (5000, "₹5,000"), (54999, "₹54,999"), (100000, "₹1,00,000"),
                                         (154999, "₹1,54,999"), (12345678, "₹1,23,45,678")])
def test_money_uses_indian_grouping(amount, text):
    assert P.money(amount) == text


# --------------------------------------------------------------------------- Kitebird's rules


def test_return_window_counts_from_delivery_and_includes_the_last_day():
    assert verdict(delivered_on=TODAY - timedelta(days=30)).ok
    late = verdict(delivered_on=TODAY - timedelta(days=31))
    assert (late.ok, late.rule) == (False, P.RETURN_WINDOW)
    assert "14 December 2026" in late.reason


def test_opened_electronics_cannot_be_returned_but_opened_apparel_can():
    assert verdict(category="electronics", condition="opened").rule == P.OPENED_ITEM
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
    expected = TODAY - timedelta(days=7)
    assert KITEBIRD.is_lost(shipment_status="lost", expected_on=TODAY, today=TODAY)
    assert not KITEBIRD.is_lost(shipment_status="in_transit", expected_on=expected, today=TODAY)
    assert KITEBIRD.is_lost(shipment_status="in_transit", expected_on=expected - timedelta(days=1), today=TODAY)
    assert not KITEBIRD.is_lost(shipment_status="delivered", expected_on=expected - timedelta(days=9), today=TODAY)


def test_refund_limit_is_per_order_so_splitting_does_not_avoid_it():
    assert not KITEBIRD.needs_approval(0, 5000)
    assert KITEBIRD.needs_approval(0, 5001)
    assert not KITEBIRD.needs_approval(3999, 1001)
    assert KITEBIRD.needs_approval(3999, 2999)


def test_cancel_any_time_before_shipping():
    placed = TODAY - timedelta(days=20)
    assert KITEBIRD.cancel_verdict("placed", placed, TODAY).ok
    assert KITEBIRD.cancel_verdict("shipped", placed, TODAY).rule == P.ALREADY_SHIPPED
    assert KITEBIRD.cancel_verdict("delivered", placed, TODAY).rule == P.ALREADY_SHIPPED
    assert not KITEBIRD.cancel_verdict("cancelled", placed, TODAY).ok


# --------------------------------------------------------------------------- Glowleaf's rules, on the same inputs


def test_glowleaf_window_is_7_days():
    assert verdict(GLOWLEAF, category="skincare", delivered_on=TODAY - timedelta(days=7)).ok
    late = verdict(GLOWLEAF, category="skincare", delivered_on=TODAY - timedelta(days=8))
    assert late.rule == P.RETURN_WINDOW and "7-day" in late.reason


def test_glowleaf_takes_nothing_back_opened_and_no_minis():
    assert verdict(GLOWLEAF, category="haircare", condition="opened").rule == P.OPENED_ITEM
    assert verdict(GLOWLEAF, category="minis").rule == P.NOT_RETURNABLE
    assert verdict(GLOWLEAF, category="skincare").ok


def test_glowleaf_limit_lost_parcels_and_cancellation():
    assert GLOWLEAF.needs_approval(0, 2001) and not GLOWLEAF.needs_approval(0, 2000)
    six_days_late = TODAY - timedelta(days=6)
    assert GLOWLEAF.is_lost(shipment_status="in_transit", expected_on=six_days_late, today=TODAY)
    assert not KITEBIRD.is_lost(shipment_status="in_transit", expected_on=six_days_late, today=TODAY)
    assert GLOWLEAF.cancel_verdict("placed", TODAY - timedelta(days=1), TODAY).ok
    assert GLOWLEAF.cancel_verdict("placed", TODAY - timedelta(days=2), TODAY).rule == P.CANCEL_WINDOW
    assert GLOWLEAF.pay_on_delivery("cash on delivery") and not KITEBIRD.pay_on_delivery("Cash on delivery")


def test_same_inputs_different_answers():
    """The leak check in one test: every case is allowed by one business's rules and refused by the other's."""
    cases = [dict(category="home", delivered_on=TODAY - timedelta(days=20)),  # window
             dict(category="home", condition="opened")]  # opened, not electronics
    for case in cases:
        assert verdict(KITEBIRD, **case).ok
        glow = dict(case, category="skincare")
        assert not verdict(GLOWLEAF, **glow).ok


# --------------------------------------------------------------------------- the files


@pytest.mark.parametrize("name", available())
def test_policy_md_matches_the_policy_file(name):
    """policy.md is what people read; regenerate it with `policybound -b <name> policy --write` after editing
    policy.toml."""
    b = load_business(name)
    assert b.policy_md.read_text() == b.policy.render()


def test_policy_text_states_the_numbers():
    for policy, fragments in [
        (KITEBIRD, ("30 days of delivery", "₹5,000 per order", "within 14 days", "more than 7 days past",
                    "After 3 failed attempts", "your email address")),
        (GLOWLEAF, ("7 days of delivery", "₹2,000 per order", "within 5 days", "more than 5 days past",
                    "within 1 day of placing", "minis", "cash on delivery", "phone number")),
    ]:
        text = policy.render()
        for fragment in fragments:
            assert fragment in text, (policy.name, fragment)


GOOD = (load_business("kitebird").root / "policy.toml").read_text()


@pytest.mark.parametrize("change,message", [
    (("window_days = 30", "window_days = -1"), "returns.window_days: Input should be greater than or equal to 0"),
    (("window_days = 30", "window_days = \"thirty\""), "returns.window_days: Input should be a valid integer"),
    (("approval_threshold = 5000", "aproval_threshold = 5000"), "refunds.aproval_threshold: not a policy setting"),
    (("method = \"email\"", "method = \"sms\""), "verification.method: Input should be 'email' or 'phone'"),
    (("opened_not_returnable = [\"electronics\"]", "opened_not_returnable = [\"gadgets\"]"),
     "unknown categories ['gadgets']"),
    (("damaged_topic = \"defect_or_damage\"", "damaged_topic = \"breakage\""), "'breakage' is not one of the"),
    (("[store]", "[store]\nnam = \"x\""), "store.nam: not a policy setting"),
])
def test_bad_policy_files_get_clear_errors(change, message):
    with pytest.raises(PolicyError) as e:
        Policy.from_toml(GOOD.replace(*change), source="kitebird/policy.toml")
    assert message in str(e.value)
    assert str(e.value).startswith("kitebird/policy.toml has")


def test_every_problem_is_reported_at_once():
    text = GOOD.replace("window_days = 30", "window_days = -1").replace("method = \"email\"", "method = \"sms\"")
    with pytest.raises(PolicyError, match="has 2 problems") as e:
        Policy.from_toml(text)
    assert "returns.window_days" in str(e.value) and "verification.method" in str(e.value)


def test_missing_section_and_broken_toml():
    with pytest.raises(PolicyError, match="refunds: Field required"):
        Policy.from_toml(GOOD.replace("[refunds]", "[refundz]"))
    with pytest.raises(PolicyError, match="not valid TOML"):
        Policy.from_toml("[store\nname = 1")
