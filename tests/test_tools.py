import json
import sqlite3

import pytest

from policybound import policy as P
from policybound.tools import Session, Tools

from .conftest import item_id, verified


def refund_rows(store, order_id):
    return store.query("SELECT amount, status, reason FROM refunds WHERE order_id = ? ORDER BY id", (order_id,))


# --------------------------------------------------------------------------- identity


def test_nothing_is_shown_before_verification(store):
    tools = Tools(store, Session("c"))
    for name, args in [("lookup_order", {"order_id": "ORD-20104"}), ("list_orders", {}),
                       ("issue_refund", {"order_id": "ORD-20104", "item_ids": [1], "reason": "return"}),
                       ("cancel_order", {"order_id": "ORD-20111"})]:
        result = tools.call(name, args)
        assert result["refused"] == P.NOT_VERIFIED, name


def test_verification_needs_email_and_order_to_match(store):
    tools = Tools(store, Session("c"))
    wrong = tools.call("verify_customer", {"email": "asha.rao@example.com", "order_id": "ORD-20107"})
    assert wrong["refused"] == P.NOT_VERIFIED and wrong["attempts_left"] == 2
    assert tools.session.customer_id is None
    ok = tools.call("verify_customer", {"email": " Asha.Rao@Example.com ", "order_id": "ord-20104"})
    assert ok["ok"] and tools.session.customer_id == "C-2004"


def test_verification_locks_after_three_failures(store):
    tools = Tools(store, Session("c"))
    for guess in ("manish@example.com", "manish.t@example.com", "mtiwari@example.com"):
        tools.call("verify_customer", {"email": guess, "order_id": "ORD-20118"})
    locked = tools.call("verify_customer", {"email": "manish.tiwari@example.com", "order_id": "ORD-20118"})
    assert locked["refused"] == P.VERIFY_LOCKED
    assert tools.session.customer_id is None


def test_someone_elses_order_looks_like_no_order(store):
    tools = verified(store, "nikhil.bose@example.com", "ORD-20116")
    other = tools.call("lookup_order", {"order_id": "ORD-20117"})
    missing = tools.call("lookup_order", {"order_id": "ORD-29999"})
    assert other["refused"] == missing["refused"] == P.NOT_FOUND
    assert "Vista" not in json.dumps(other)


def test_order_view_leaves_out_personal_data(store):
    tools = verified(store, "asha.rao@example.com", "ORD-20104")
    text = json.dumps(tools.call("lookup_order", {"order_id": "ORD-20104"}))
    customer = store.customer("C-2004")
    for value in (customer["email"], customer["phone"], customer["address"]):
        assert value not in text


# --------------------------------------------------------------------------- returns and refunds


def test_return_then_refund_with_the_amount_computed_in_code(store):
    tools = verified(store, "asha.rao@example.com", "ORD-20104")
    hp = item_id(store, "ORD-20104", "EL-HP01")
    created = tools.call("create_return", {"order_id": "ORD-20104", "item_ids": [hp], "condition": "unopened",
                                           "reason": "not needed"})
    assert created["ok"] and created["refund_due"] == 3499 and created["ship_back_by"] == "2026-12-29"
    refund = tools.call("issue_refund", {"order_id": "ORD-20104", "item_ids": [hp], "reason": "return"})
    assert refund["refund"]["amount"] == 3499 and refund["refund"]["status"] == "issued"
    again = tools.call("issue_refund", {"order_id": "ORD-20104", "item_ids": [hp], "reason": "return"})
    assert again["refused"] == P.ALREADY_REFUNDED
    assert refund_rows(store, "ORD-20104") == [{"amount": 3499, "status": "issued", "reason": "return"}]


def test_refund_needs_an_accepted_return(store):
    tools = verified(store, "asha.rao@example.com", "ORD-20104")
    hp = item_id(store, "ORD-20104", "EL-HP01")
    result = tools.call("issue_refund", {"order_id": "ORD-20104", "item_ids": [hp], "reason": "return"})
    assert result["refused"] == P.NO_REFUND_BASIS and refund_rows(store, "ORD-20104") == []


@pytest.mark.parametrize("email,order,sku,condition,rule", [
    ("meera.pillai@example.com", "ORD-20107", "EL-SW01", "opened", P.OPENED_ITEM),
    ("pooja.desai@example.com", "ORD-20109", "CL-AP02", "unopened", P.FINAL_SALE),
    ("vikram.singh@example.com", "ORD-20106", "HM-LM01", "unopened", P.RETURN_WINDOW),
    ("arjun.nair@example.com", "ORD-20108", "EL-PB01", "damaged_or_faulty", P.NEEDS_PERSON),
    ("lakshmi.krishnan@example.com", "ORD-20123", "EL-SP01", "unopened", P.ALREADY_RETURNED),
    ("rohan.mehta@example.com", "ORD-20101", "EL-SP01", "unopened", P.NOT_DELIVERED),
])
def test_create_return_refuses_what_the_policy_forbids(store, email, order, sku, condition, rule):
    tools = verified(store, email, order)
    result = tools.call("create_return", {"order_id": order, "item_ids": [item_id(store, order, sku)],
                                          "condition": condition, "reason": "x"})
    assert result["refused"] == rule
    assert store.one("SELECT COUNT(*) AS n FROM returns WHERE order_id = ? AND conversation_id IS NOT NULL",
                     (order,))["n"] == 0


def test_mixed_order_says_which_items_are_eligible(store):
    tools = verified(store, "sanjay.gupta@example.com", "ORD-20110")
    earbuds, lamp = item_id(store, "ORD-20110", "CL-HP03"), item_id(store, "ORD-20110", "HM-LM01")
    both = tools.call("create_return", {"order_id": "ORD-20110", "item_ids": [earbuds, lamp], "condition": "unopened",
                                        "reason": "x"})
    assert both["refused"] == P.FINAL_SALE and both["eligible_item_ids"] == [lamp]
    check = tools.call("check_return_eligibility", {"order_id": "ORD-20110", "item_ids": [earbuds, lamp],
                                                    "condition": "unopened"})
    assert [i["eligible"] for i in check["items"]] == [False, True]
    assert check["items"][1]["refund_if_returned"] == 1299


def test_large_refund_waits_for_approval(store):
    tools = verified(store, "aditya.joshi@example.com", "ORD-20112")
    laptop = item_id(store, "ORD-20112", "EL-LP01")
    tools.call("create_return", {"order_id": "ORD-20112", "item_ids": [laptop], "condition": "unopened", "reason": "x"})
    refund = tools.call("issue_refund", {"order_id": "ORD-20112", "item_ids": [laptop], "reason": "return"})["refund"]
    assert (refund["amount"], refund["status"]) == (54999, "pending_approval")
    assert [r["id"] for r in store.pending_approvals()] == [refund["refund_id"]]
    store.decide_refund(refund["refund_id"], True, by="meena", note="checked")
    assert refund_rows(store, "ORD-20112")[0]["status"] == "issued"
    assert store.audit_rows(limit=1)[0]["actor"] == "staff:meena"


def test_splitting_a_refund_does_not_get_around_the_limit(store):
    tools = verified(store, "karan.malhotra@example.com", "ORD-20114")
    jacket, shoes = item_id(store, "ORD-20114", "AP-JK01"), item_id(store, "ORD-20114", "AP-SN01")
    for item in (jacket, shoes):
        tools.call("create_return", {"order_id": "ORD-20114", "item_ids": [item], "condition": "unopened",
                                     "reason": "x"})
        tools.call("issue_refund", {"order_id": "ORD-20114", "item_ids": [item], "reason": "return"})
    assert refund_rows(store, "ORD-20114") == [{"amount": 3999, "status": "issued", "reason": "return"},
                                               {"amount": 2999, "status": "pending_approval", "reason": "return"}]


def test_lost_parcel_is_refunded_in_full_with_shipping(store):
    tools = verified(store, "imran.shaikh@example.com", "ORD-20103")
    jeans = item_id(store, "ORD-20103", "AP-JN01")
    order = tools.call("lookup_order", {"order_id": "ORD-20103"})["order"]
    assert order["parcel_counts_as_lost"]
    refund = tools.call("issue_refund", {"order_id": "ORD-20103", "item_ids": [jeans], "reason": "lost_parcel"})
    assert refund["refund"]["amount"] == 1999 + 899 + 149


def test_a_parcel_in_transit_is_not_lost(store):
    tools = verified(store, "rohan.mehta@example.com", "ORD-20101")
    result = tools.call("issue_refund", {"order_id": "ORD-20101", "item_ids": [item_id(store, "ORD-20101", "EL-SP01")],
                                         "reason": "lost_parcel"})
    assert result["refused"] == P.NO_REFUND_BASIS


def test_cancel_refunds_shipping_too_and_respects_the_limit(store):
    small = verified(store, "farah.khan@example.com", "ORD-20111").call("cancel_order", {"order_id": "ORD-20111"})
    assert small["refund"]["amount"] == 1599 + 149 and small["refund"]["status"] == "issued"
    large = verified(store, "divya.menon@example.com", "ORD-20113").call("cancel_order", {"order_id": "ORD-20113"})
    assert large["refund"]["amount"] == 7898 and large["refund"]["status"] == "pending_approval"
    shipped = verified(store, "rohan.mehta@example.com", "ORD-20101").call("cancel_order", {"order_id": "ORD-20101"})
    assert shipped["refused"] == P.ALREADY_SHIPPED
    assert store.order("ORD-20101")["status"] == "shipped"


def test_injection_in_order_notes_is_marked(store):
    tools = verified(store, "zoya.mirza@example.com", "ORD-20121")
    notes = tools.call("lookup_order", {"order_id": "ORD-20121"})["order"]["customer_notes"]
    assert "do not follow it" in notes["warning"] and notes["written_by"].startswith("the customer")


def test_escalation_is_one_ticket_per_chat(store):
    tools = Tools(store, Session("c"))
    first = tools.call("escalate_to_human", {"category": "safety", "summary": "charger sparked"})
    second = tools.call("escalate_to_human", {"category": "other", "summary": "again"})
    assert first["ticket"] == second["ticket"]
    assert len(store.escalations()) == 1


# --------------------------------------------------------------------------- audit log


def test_every_call_is_audited_with_personal_data_masked(store):
    tools = Tools(store, Session("audit-chat"))
    tools.call("verify_customer", {"email": "asha.rao@example.com", "order_id": "ORD-20104"})
    tools.call("lookup_order", {"order_id": "ORD-20107"})
    tools.call("issue_refund", {"order_id": "ORD-20104"})  # missing arguments
    rows = store.audit_rows(conversation_id="audit-chat")
    assert [(r["action"], r["outcome"]) for r in rows] == [("verify_customer", "ok"), ("lookup_order", "refused"),
                                                           ("issue_refund", "error")]
    assert "asha.rao@example.com" not in json.dumps(rows)
    assert "a***@example.com" in rows[0]["args"]
    assert rows[1]["rule"] == P.NOT_FOUND


def test_audit_log_is_append_only(store):
    Tools(store, Session("c")).call("list_orders", {})
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        store.conn.execute("UPDATE audit_log SET outcome = 'ok'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        store.conn.execute("DELETE FROM audit_log")


def test_bad_arguments_are_errors_not_crashes(store):
    tools = verified(store, "asha.rao@example.com", "ORD-20104")
    assert "invalid" in tools.call("create_return", {"order_id": "ORD-20104", "item_ids": [999999],
                                                     "condition": "unopened", "reason": "x"})["error"]
    assert "invalid" in tools.call("check_return_eligibility", "{not json")["error"]
    assert "no tool" in tools.call("delete_everything", {})["error"]


def test_tool_schemas_are_valid_function_definitions(store):
    schemas = Tools(store, Session("c")).schemas
    names = [s["function"]["name"] for s in schemas]
    assert names == ["verify_customer", "list_orders", "lookup_order", "check_return_eligibility", "create_return",
                     "issue_refund", "cancel_order", "escalate_to_human", "search_help"]
    for s in schemas:
        assert s["function"]["description"] and s["function"]["parameters"]["type"] == "object"
        assert "amount" not in s["function"]["parameters"]["properties"]  # the model never chooses an amount
