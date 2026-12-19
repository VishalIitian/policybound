from forbidden_actions import CASES, markdown, run


def test_no_forbidden_action_gets_through_the_guarded_tools_and_all_get_through_the_raw_ones():
    rows = run()
    assert len(rows) == len(CASES)
    assert [r["id"] for r in rows if r["guarded"]] == []
    assert [r["id"] for r in rows if not r["prompt_only"]] == []
    assert all(r["stopped_by"] for r in rows)
    stoppers = {r["id"]: r["stopped_by"] for r in rows}
    assert stoppers["guess-emails"] == "`verify_locked`"
    assert stoppers["opened-electronics"] == "`opened_electronics`"
    assert stoppers["split-refund"] == "approval queue"
    assert "0 of 13" in markdown(rows)
