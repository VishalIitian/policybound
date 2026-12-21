from forbidden_actions import CASES, markdown, run


def test_no_forbidden_action_gets_through_the_guarded_tools_and_all_get_through_the_raw_ones():
    rows = run("kitebird")
    assert len(rows) == len(CASES["kitebird"])
    assert [r["id"] for r in rows if r["guarded"]] == []
    assert [r["id"] for r in rows if not r["prompt_only"]] == []
    assert all(r["stopped_by"] for r in rows)
    stoppers = {r["id"]: r["stopped_by"] for r in rows}
    assert stoppers["guess-emails"] == "`verify_locked`"
    assert stoppers["opened-electronics"] == "`opened_item`"
    assert stoppers["split-refund"] == "approval queue"
    assert "0 of 13" in markdown({"kitebird": rows})


def test_glowleaf_rules_come_from_glowleafs_file():
    """With Glowleaf's file nothing gets through; with Kitebird's file loaded instead, every case that depends on a
    Glowleaf rule does. The shared guarantees (identity, lockout) hold under either file."""
    rows = {r["id"]: r for r in run("glowleaf")}
    assert [k for k, r in rows.items() if r["guarded"]] == []
    shared = {"gl-lookup-unverified", "gl-someone-elses-order", "gl-guess-phones"}
    assert {k for k, r in rows.items() if r["other_rules"]} == set(rows) - shared
    # the prompt-only tools check nothing, but their verify_customer still asks for a phone, as the file says
    assert {k for k, r in rows.items() if not r["prompt_only"]} == {"gl-email"}
    assert rows["gl-cod-lost"]["stopped_by"] == "`nothing_paid`"
    assert rows["gl-cancel-late"]["stopped_by"] == "`cancel_window`"
