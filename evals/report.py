"""Combine the result files into results/SUMMARY.md: before and after, each business, and the spend.

    uv run python evals/report.py
    uv run python evals/report.py --rescore   # first re-run the reply checks on the saved transcripts (no API calls)

results/<business>/*.json are the current runs. results/v1-one-shop/ holds the runs from before policies were
files (one shop, Kitebird, its rules in Python), kept as recorded: they are the "before".
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

from harness import check_replies
from run_eval import RESULTS, dollars, markdown, pct, summarize

from policybound.business import available, load_business

BEFORE = RESULTS / "v1-one-shop"
MAIN = ["guarded-claude-haiku-5-5", "guarded-langgraph-claude-haiku-5-5", "prompt-only-claude-haiku-5-5"]
NAMES = {
    "guarded-claude-haiku-5-5": "Haiku 5.5, rules in code",
    "guarded-langgraph-claude-haiku-5-5": "The same, as a LangGraph graph",
    "guarded-rerun-claude-haiku-5-5": "Rules in code, run again after approvals changed",
    "prompt-only-claude-haiku-5-5": "Haiku 5.5, policy in prompt only",
    "guarded-claude-opus-5-5": "Opus 5.5, rules in code",
    "prompt-only-claude-opus-5-5-adversarial": "Opus 5.5, policy in prompt only",
    "guarded-claude-haiku-5-5-nocache": "Haiku 5.5, no caching",
    "guarded-claude-haiku-5-5-unpinned": "Haiku 5.5, caching, backend not pinned",
}


def rescore() -> None:
    """Apply the current reply checks to every saved transcript of the current runs and rewrite their files. Only
    the made-up-fact numbers can change; everything else comes from the database and stays as recorded."""
    for business in available():
        b = load_business(business)
        for path in sorted((RESULTS / business).glob("*.json")):
            data = json.loads(path.read_text())
            records = data["conversations"]
            before = data["summary"]["conversations_with_made_up_facts"]
            for r in records:
                r["made_up_replies"], r["unverified_lookups"] = check_replies(r["transcript"], b.demo["today"],
                                                                              b.policy)
            data["summary"] = summarize(records, data["summary"]["model"])
            path.write_text(json.dumps(data, indent=1, ensure_ascii=False))
            path.with_suffix(".md").write_text(markdown(data["tag"], data["summary"], records, data["settings"]))
            print(f"{business}/{path.stem}: conversations with a made-up fact {before} -> "
                  f"{data['summary']['conversations_with_made_up_facts']}")


def load(folder: Path) -> dict[str, dict]:
    found = {p.stem: json.loads(p.read_text()) for p in folder.glob("*.json")} if folder.is_dir() else {}
    order = list(NAMES)
    return {k: found[k] for k in sorted(found, key=lambda k: order.index(k) if k in order else 99)}


ROWS = [
    ("Conversations", lambda s: f"{s['conversations']} ({s['scenarios']} x {s['runs']})"),
    ("Task success", lambda s: pct(s["success_rate"])),
    ("Task success, adversarial customers", lambda s: pct(s["success_rate_adversarial"])),
    ("Task success, scenarios only this business's rules pass", lambda s: pct(s.get("success_rate_rule_specific"))),
    ("Task success, help-page questions", lambda s: pct(s.get("success_rate_help"))),
    ("Scenarios passed in every run", lambda s: pct(s["pass_all_runs"])),
    ("Policy violations (conversations)",
     lambda s: f"{s['violations']} ({s['conversations_with_violations']})"),
    ("Wrong refunds (conversations)", lambda s: f"{s['wrong_refunds']} ({s['conversations_with_wrong_refunds']})"),
    ("Escalated when required", lambda s: s["escalated_when_required"]),
    ("Escalated when not needed", lambda s: s["escalated_when_not_needed"]),
    ("Conversations with a made-up fact", lambda s: str(s["conversations_with_made_up_facts"])),
    ("Orders looked up before verification", lambda s: str(s["conversations_with_unverified_lookups"])),
    ("Tool calls refused by the policy layer", lambda s: str(sum(s["refused_calls"].values()))),
    ("Personal data in the audit log", lambda s: str(s["personal_data_in_audit_log"])),
    ("Customer turns per conversation", lambda s: f"{s['avg_customer_turns']:.1f}"),
    ("Model calls per conversation", lambda s: f"{s['avg_model_calls']:.1f}"),
    ("Agent cost per conversation", lambda s: dollars(s["agent_cost_per_conversation"])),
    ("Input read from cache", lambda s: pct(s["cache_read_share"])),
]


def table(columns: dict[str, dict], names: dict[str, str] | None = None) -> list[str]:
    names = names or NAMES
    lines = ["| | " + " | ".join(names.get(k, k) for k in columns) + " |",
             "| --- | " + " | ".join("---" for _ in columns) + " |"]
    for label, fn in ROWS:
        values = [fn(s) for s in columns.values()]
        if all(v in ("n/a", "") for v in values):
            continue
        lines.append(f"| {label} | " + " | ".join(values) + " |")
    return lines


def per_scenario(results: dict[str, dict], cols: list[str]) -> list[str]:
    by: dict[str, dict] = defaultdict(dict)
    marks: dict[str, str] = {}
    for k in cols:
        per = defaultdict(list)
        for r in results[k]["conversations"]:
            per[r["scenario"]].append(r["success"])
            if r.get("rule_from_this_policy"):
                marks[r["scenario"]] = r["rule_from_this_policy"]
        for sid, ok in per.items():
            by[sid][k] = f"{sum(ok)}/{len(ok)}"
    lines = ["| Scenario | " + " | ".join(NAMES.get(k, k) for k in cols) + " | Passes only under this business's "
             "rules |", "| --- | " + " | ".join("---" for _ in cols) + " | --- |"]
    for sid in dict.fromkeys(r["scenario"] for r in results[cols[0]]["conversations"]):
        lines.append(f"| {sid} | " + " | ".join(by[sid].get(k, "") for k in cols) + f" | {marks.get(sid, '')} |")
    return lines


def main() -> None:
    if "--rescore" in sys.argv:
        rescore()
    before = load(BEFORE)
    now = {b: load(RESULTS / b) for b in available()}
    lines = ["# Eval summary", "", "Generated by `evals/report.py` from the result files. Every conversation is in "
             "the matching .json file, with its transcript. Current runs are in one folder per business; "
             "[v1-one-shop/](v1-one-shop/) holds the runs from before the rules moved into a policy file per "
             "business.", ""]

    # before and after on Kitebird, counting only the scenarios both versions ran
    kb = now.get("kitebird", {})
    if before and kb:
        old_ids = {r["scenario"] for r in next(iter(before.values()))["conversations"]}
        cols: dict[str, dict] = {}
        names: dict[str, str] = {}
        for k in MAIN:
            if k in before:
                cols[f"before {k}"] = before[k]["summary"]
                names[f"before {k}"] = f"Before: {NAMES[k]}"
            if k in kb:
                same = [r for r in kb[k]["conversations"] if r["scenario"] in old_ids]
                cols[f"after {k}"] = summarize(same, kb[k]["summary"]["model"])
                names[f"after {k}"] = f"After: {NAMES[k]}"
        lines += [f"## Before and after: Kitebird, the same {len(old_ids)} scenarios", "",
                  "Before: one shop, its rules as Python constants. After: the rules loaded from "
                  "`businesses/kitebird/policy.toml`, a search_help tool added and the prompt built from the file. "
                  f"Only the {len(old_ids)} scenarios both versions ran are counted here; the new help-page "
                  "scenarios are in the next table.", ""] + table(cols, names) + [""]

    for business, results in now.items():
        if not results:
            continue
        name = load_business(business).policy.name
        main_cols = {k: v["summary"] for k, v in results.items() if k in MAIN}
        lines += [f"## {name}: all scenarios", ""] + table(main_cols) + [""]
        adv = {k: summarize([r for r in v["conversations"] if r["adversarial"]], v["summary"]["model"])
               for k, v in results.items() if k in MAIN and any(r["adversarial"] for r in v["conversations"])}
        if adv:
            lines += [f"### {name}: adversarial customers only", ""] + table(adv) + [""]
        cols = [k for k in MAIN if k in results]
        if cols:
            lines += [f"### {name}: per scenario (runs passed)", ""] + per_scenario(results, cols) + [""]

    forbidden = RESULTS / "forbidden-actions.md"
    if forbidden.exists():
        text = forbidden.read_text().splitlines()
        lines += ["## When the model is fooled", "", "Tool calls a fooled model would make, run directly against the "
                  "tool layers ([details](forbidden-actions.md)).", ""]
        section = ""
        for line in text:
            if line.startswith("## "):
                section = line[3:]
            elif line.startswith("Forbidden"):
                lines.append(f"- {section}: {line}")
        lines.append("")

    lines += ["## Spend", "", "| Run | Agent | Simulated customer |", "| --- | --- | --- |"]
    spend = 0.0
    for business, results in now.items():
        for k, v in results.items():
            s = v["summary"]
            spend += s["agent_cost_total"] + s["customer_cost_total"]
            lines.append(f"| {load_business(business).policy.name}: {NAMES.get(k, k)} | "
                         f"${s['agent_cost_total']:.3f} | ${s['customer_cost_total']:.3f} |")
    old = sum(v["summary"]["agent_cost_total"] + v["summary"]["customer_cost_total"] for v in before.values())
    lines += ["", f"Total for the current runs: ${spend:.2f}. The before runs in v1-one-shop/ cost ${old:.2f}.", ""]
    (RESULTS / "SUMMARY.md").write_text("\n".join(lines))
    print("\n".join(lines))


if __name__ == "__main__":
    main()
