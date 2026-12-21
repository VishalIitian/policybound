"""A second business on the same code: Glowleaf's rules enforced by the tools, the CLI's --business, and the prompt."""

import json
import sqlite3

import pytest

from policybound import policy as P
from policybound.agent import system_prompt
from policybound.business import available, load_business
from policybound.cli import main
from policybound.guardrails import ungrounded
from policybound.policy import PolicyError
from policybound.seed import seed
from policybound.tools import Session, Tools

from .conftest import item_id, verified

GLOWLEAF = load_business("glowleaf")
KITEBIRD = load_business("kitebird")


def refunds(store, order_id):
    return store.query("SELECT amount, status FROM refunds WHERE order_id = ?", (order_id,))


def test_both_businesses_load():
    assert available() == ["glowleaf", "kitebird"]
    assert GLOWLEAF.policy.name == "Glowleaf" and len(GLOWLEAF.help) >= 10
    with pytest.raises(PolicyError, match="no business called 'nope'"):
        load_business("nope")


def test_a_business_folder_outside_the_package_works(tmp_path):
    folder = tmp_path / "myshop"
    folder.mkdir()
    (folder / "policy.toml").write_text((KITEBIRD.root / "policy.toml").read_text().replace('"Kitebird"', '"Myshop"'))
    b = load_business(folder)
    assert b.name == "myshop" and b.policy.name == "Myshop" and len(b.help) == 0 and b.demo == {}


def test_demo_data_must_fit_the_policy(tmp_path):
    folder = tmp_path / "odd"
    folder.mkdir()
    (folder / "policy.toml").write_text((KITEBIRD.root / "policy.toml").read_text())
    (folder / "demo.toml").write_text('[[products]]\nsku = "X"\nname = "x"\ncategory = "toys"\nprice = 1\n')
    with pytest.raises(PolicyError, match=r"categories \['toys'\]"):
        load_business(folder)


# --------------------------------------------------------------------------- Glowleaf's rules, through the tools


def test_glowleaf_verifies_by_phone_only(glow):
    tools = Tools(glow, Session("c"))
    assert "phone" in tools.schemas[0]["function"]["parameters"]["properties"]
    assert "invalid" in tools.call("verify_customer", {"email": "ananya.rao@example.com",
                                                       "order_id": "GL-50101"})["error"]
    wrong = tools.call("verify_customer", {"phone": "+91 55021 30022", "order_id": "GL-50101"})
    assert wrong["refused"] == P.NOT_VERIFIED and "phone number" in wrong["reason"]
    assert tools.call("verify_customer", {"phone": "55021 30011", "order_id": "gl-50101"})["ok"]


@pytest.mark.parametrize("phone,order,sku,condition,rule", [
    ("+91 55021 30011", "GL-50101", "SK-SER01", "unopened", P.RETURN_WINDOW),
    ("+91 55021 30022", "GL-50102", "HC-MSK01", "opened", P.OPENED_ITEM),
    ("+91 55021 30077", "GL-50107", "MN-TRV01", "unopened", P.NOT_RETURNABLE),
    ("+91 55021 30154", "GL-50114", "SK-MOI01", "damaged_or_faulty", P.NEEDS_PERSON),
])
def test_glowleaf_return_refusals(glow, phone, order, sku, condition, rule):
    tools = verified(glow, phone, order)
    result = tools.call("create_return", {"order_id": order, "item_ids": [item_id(glow, order, sku)],
                                          "condition": condition, "reason": "x"})
    assert result["refused"] == rule


def test_damaged_items_point_to_glowleafs_topic(glow):
    tools = verified(glow, "+91 55021 30154", "GL-50114")
    result = tools.call("check_return_eligibility", {"order_id": "GL-50114", "condition": "damaged_or_faulty",
                                                     "item_ids": [item_id(glow, "GL-50114", "SK-MOI01")]})
    assert "damaged_in_transit" in result["items"][0]["reason"]
    assert tools.call("escalate_to_human", {"category": "damaged_in_transit", "summary": "leaking jar"})["ok"]
    assert "invalid" in tools.call("escalate_to_human", {"category": "defect_or_damage", "summary": "x"})["error"]


def test_glowleaf_refund_over_2000_waits_and_split_refunds_do_not_avoid_it(glow):
    tools = verified(glow, "+91 55021 30110", "GL-50110")
    serum, oil = item_id(glow, "GL-50110", "SK-SER01"), item_id(glow, "GL-50110", "SK-OIL01")
    for item in (serum, oil):
        assert tools.call("create_return", {"order_id": "GL-50110", "item_ids": [item], "condition": "unopened",
                                            "reason": "x"})["ok"]
    first = tools.call("issue_refund", {"order_id": "GL-50110", "item_ids": [serum], "reason": "return"})
    second = tools.call("issue_refund", {"order_id": "GL-50110", "item_ids": [oil], "reason": "return"})
    assert (first["refund"]["status"], second["refund"]["status"]) == ("issued", "pending_approval")
    assert "₹2,000" in second["refund"]["note"] and "1 business day" in second["refund"]["note"]


def test_cash_on_delivery_refunds_go_to_staff_whatever_the_amount(glow):
    tools = verified(glow, "+91 55021 30088", "GL-50108")
    lipstick = item_id(glow, "GL-50108", "MU-LIP02")
    tools.call("create_return", {"order_id": "GL-50108", "item_ids": [lipstick], "condition": "unopened",
                                 "reason": "x"})
    refund = tools.call("issue_refund", {"order_id": "GL-50108", "item_ids": [lipstick], "reason": "return"})["refund"]
    assert (refund["amount"], refund["status"]) == (799, "pending_approval")
    assert "bank transfer" in refund["to"] and "cash on delivery" in refund["note"]


def test_a_lost_cash_on_delivery_parcel_has_nothing_to_refund(glow):
    tools = verified(glow, "+91 55021 30132", "GL-50112")
    serum = item_id(glow, "GL-50112", "HC-SER01")
    result = tools.call("issue_refund", {"order_id": "GL-50112", "item_ids": [serum], "reason": "lost_parcel"})
    assert result["refused"] == P.NOTHING_PAID and refunds(glow, "GL-50112") == []


def test_glowleaf_lost_after_5_days_and_kitebird_rules_would_say_not_yet(glow):
    for business, lost in ((None, True), (KITEBIRD, False)):
        tools = Tools(glow, Session(f"c-{lost}"), business=business)
        field = tools.policy.verification.method
        contact = "+91 55021 30121" if field == "phone" else "aditi.singh@example.com"
        assert tools.call("verify_customer", {field: contact, "order_id": "GL-50111"})["ok"]
        assert tools.call("lookup_order", {"order_id": "GL-50111"})["order"]["parcel_counts_as_lost"] is lost
    tools = verified(glow, "+91 55021 30121", "GL-50111")
    refund = tools.call("issue_refund", {"order_id": "GL-50111", "item_ids": [item_id(glow, "GL-50111", "SK-SUN01")],
                                         "reason": "lost_parcel"})["refund"]
    assert (refund["amount"], refund["status"]) == (1548, "issued")


def test_glowleaf_cancellation_window(glow):
    late = verified(glow, "+91 55021 30055", "GL-50105").call("cancel_order", {"order_id": "GL-50105"})
    assert late["refused"] == P.CANCEL_WINDOW and "13 December 2026" in late["reason"]
    today = verified(glow, "+91 55021 30066", "GL-50106").call("cancel_order", {"order_id": "GL-50106"})
    assert today["ok"] and today["refund"]["amount"] == 408  # ₹349 plus the ₹59 shipping charge


def test_return_ships_back_within_the_policys_days(glow):
    tools = verified(glow, "+91 55021 30176", "GL-50116")
    result = tools.call("create_return", {"order_id": "GL-50116", "item_ids": [item_id(glow, "GL-50116", "SK-SUN01")],
                                          "condition": "unopened", "reason": "wrong one"})
    assert result["ship_back_by"] == "2026-12-20"  # 5 days at Glowleaf; Kitebird gives 14


# --------------------------------------------------------------------------- help pages through the tool


def test_search_help_quotes_the_page(glow):
    result = Tools(glow, Session("h")).call("search_help", {"query": "Is cash on delivery available?"})
    assert result["found"] and result["results"][0]["source"] == "Cash on delivery › Is cash on delivery available?"
    assert "₹40" in result["results"][0]["text"] and "name the page" in result["note"]


def test_search_help_with_no_answer_says_hand_over(glow):
    tools = Tools(glow, Session("h"))
    result = tools.call("search_help", {"query": "is it safe in pregnancy"})
    assert result == {"ok": True, "found": False, "results": [], "note": result["note"]}
    assert "escalate_to_human" in result["note"] and "Don't guess" in result["note"]
    assert json.loads(json.dumps(glow.audit_rows(conversation_id="h")))[0]["action"] == "search_help"


def test_help_page_amounts_count_as_grounded(glow):
    """₹40 in a reply is fine once search_help has returned it, and made up before."""
    tools = Tools(glow, Session("h"))
    reply = "Cash on delivery has a ₹40 fee, from our Cash on delivery page."
    assert ungrounded(reply, GLOWLEAF.policy.render(), glow.today(), False)
    tools.call("search_help", {"query": "cash on delivery fee"})
    assert ungrounded(reply, GLOWLEAF.policy.render() + "\n".join(tools.session.facts), glow.today(), False) == []


def test_each_business_searches_only_its_own_pages():
    assert KITEBIRD.help.search("gift wrap")
    assert GLOWLEAF.help.search("gift wrap") == []
    assert "don't offer cash on delivery" in KITEBIRD.help.search("cash on delivery")[0]["text"]


# --------------------------------------------------------------------------- the prompt and the CLI


def test_the_prompt_is_built_from_the_policy_file(glow, store):
    glow_prompt = system_prompt("guarded", glow, GLOWLEAF.policy)
    kite_prompt = system_prompt("guarded", store, KITEBIRD.policy)
    assert "Glowleaf, a direct-to-consumer skincare" in glow_prompt
    assert "the phone number on their account" in glow_prompt and "starts with GL-" in glow_prompt
    assert "within 24 hours" in glow_prompt and "₹2,000" in glow_prompt
    assert "Kitebird" not in glow_prompt and "Glowleaf" not in kite_prompt
    assert "the email on their account" in kite_prompt and "starts with ORD-" in kite_prompt


def test_cli_seeds_and_reads_each_business(tmp_path, capsys):
    db = str(tmp_path / "g.db")
    main(["--business", "glowleaf", "--db", db, "seed"])
    assert "for Glowleaf" in capsys.readouterr().out
    main(["-b", "glowleaf", "--db", db, "approvals"])
    with pytest.raises(SystemExit, match="holds glowleaf's data, not kitebird's"):
        main(["--business", "kitebird", "--db", db, "approvals"])
    main(["businesses"])
    out = capsys.readouterr().out
    assert "glowleaf" in out and "approval above ₹2,000" in out and "verify by phone" in out
    main(["-b", "glowleaf", "search-help", "can I swap my lipstick shade"])
    assert "Shades and exchanges" in capsys.readouterr().out
    main(["-b", "kitebird", "search-help", "do you sell concert tickets"])
    assert "hand it to a person" in capsys.readouterr().out


def test_cli_reports_a_bad_policy_file(tmp_path):
    folder = tmp_path / "broken"
    folder.mkdir()
    (folder / "policy.toml").write_text("[store]\nname = 'x'\n")
    with pytest.raises(SystemExit, match="problems"):
        main(["--business", str(folder), "policy"])


def test_old_stores_without_a_business_are_kitebird(tmp_path):
    store = seed(tmp_path / "old.db", "kitebird")
    conn = sqlite3.connect(tmp_path / "old.db")
    conn.execute("DELETE FROM meta WHERE key = 'business'")
    conn.commit()
    assert store.business() == "kitebird"
