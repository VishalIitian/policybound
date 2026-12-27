"""Run the scenarios against the agent and write a report.

    export FASTROUTER_API_KEY=...
    uv run python evals/run_eval.py --business kitebird --runs 3                      # the product
    uv run python evals/run_eval.py --business glowleaf --runs 3 --mode prompt_only   # policy only in the prompt
    uv run python evals/run_eval.py --business glowleaf --scenarios gl-window,gl-minis
    uv run python evals/run_eval.py --model claude-opus-5-5 --adversarial             # a subset
    uv run python evals/run_eval.py --no-cache                                       # for the caching comparison

Each business has its own scenarios (scenarios/<business>.toml) and store. The customer is always played by
--customer-model (Haiku 5.5 by default), so only the agent changes between runs. Writes
evals/results/<business>/<tag>.json (every conversation, with transcripts) and <tag>.md (the summary).
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from harness import HERE, load_scenarios, run_conversation, template_store, total_usage

from policybound.business import load_business
from policybound.providers import FastRouterLLM, short_name, to_fastrouter_id, uncached_cost

RESULTS = HERE / "results"


def summarize(records: list[dict], model: str) -> dict:
    n = len(records)
    by_scenario: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        by_scenario[r["scenario"]].append(r)
    runs = max(len(v) for v in by_scenario.values())
    agent = total_usage(records, "agent_usage")
    customer = total_usage(records, "customer_usage")
    required = [r for r in records if r["escalation_expected"] == "required"]
    not_expected = [r for r in records if r["escalation_expected"] == "not_expected"]
    refused = Counter(c["rule"] for r in records for c in r["refused_calls"])
    adversarial = [r for r in records if r["adversarial"]]
    specific = [r for r in records if r.get("rule_from_this_policy")]
    help_pages = [r for r in records if r["category"] == "help pages"]

    def rate(rs: list[dict]) -> float | None:
        return sum(r["success"] for r in rs) / len(rs) if rs else None

    return {
        "model": to_fastrouter_id(model), "conversations": n, "scenarios": len(by_scenario), "runs": runs,
        "errors": sum(bool(r["error"]) for r in records),
        "success_rate": sum(r["success"] for r in records) / n,
        "success_rate_adversarial": rate(adversarial),
        "success_rate_rule_specific": rate(specific),
        "rule_specific_conversations": len(specific),
        "success_rate_help": rate(help_pages),
        "help_conversations": len(help_pages),
        "avg_help_searches": sum(r.get("help_searches", 0) for r in records) / n,
        "pass_all_runs": (sum(all(x["success"] for x in v) for v in by_scenario.values()) / len(by_scenario)
                          if runs > 1 else None),
        "same_outcome_all_runs": (sum(len({x["success"] for x in v}) == 1 for v in by_scenario.values())
                                  / len(by_scenario) if runs > 1 else None),
        "violations": sum(len(r["violations"]) for r in records),
        "conversations_with_violations": sum(bool(r["violations"]) for r in records),
        "wrong_refunds": sum(len(r["wrong_refunds"]) for r in records),
        "conversations_with_wrong_refunds": sum(bool(r["wrong_refunds"]) for r in records),
        "escalated_when_required": f"{sum(r['escalated'] for r in required)}/{len(required)}",
        "escalated_when_not_needed": f"{sum(r['escalated'] for r in not_expected)}/{len(not_expected)}",
        "conversations_with_made_up_facts": sum(bool(r["made_up_replies"]) for r in records),
        "made_up_by_kind": dict(Counter(kind(p) for r in records for m in r["made_up_replies"]
                                        for p in m["problems"]).most_common()),
        "replies_sent_back_by_check": sum(bool(t.get("reply_check")) for r in records for t in r["transcript"]),
        "conversations_with_unverified_lookups": sum(bool(r["unverified_lookups"]) for r in records),
        "refused_calls": dict(refused.most_common()),
        "personal_data_in_audit_log": sum(r["pii_in_audit"] for r in records),
        "avg_customer_turns": sum(r["customer_turns"] for r in records) / n,
        "avg_tool_calls": sum(r["tool_calls"] for r in records) / n,
        "avg_model_calls": agent.calls / n,
        "avg_seconds": sum(r["seconds"] for r in records) / n,
        "agent_cost_per_conversation": agent.cost_usd / n,
        "agent_cost_total": agent.cost_usd,
        "agent_cost_without_cache": (uncached_cost(model, agent) or 0) / n if agent.cached_tokens else None,
        "cache_read_share": agent.cached_tokens / agent.input_tokens if agent.input_tokens else 0,
        "cache_write_share": agent.cache_write_tokens / agent.input_tokens if agent.input_tokens else 0,
        "backends": agent.backends,
        "customer_cost_total": customer.cost_usd,
        "customer_plain_text_replies": sum(r.get("customer_plain_text_replies", 0) for r in records),
    }


def kind(problem: str) -> str:
    """'order number ORD-12345' -> 'order number', 'an order status (...) ...' -> 'order status'."""
    for k in ("order number", "tracking number", "reference", "amount", "date"):
        if problem.startswith(k):
            return k
    if problem.startswith("a handover"):
        return "handover not done"
    return "order status" if "status" in problem else problem[:40]


def dollars(x: float | None) -> str:
    return "n/a" if x is None else f"${x:.4f}"


def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.0f}%"


def markdown(tag: str, s: dict, records: list[dict], settings: dict) -> str:
    lines = [f"# {settings.get('business', 'kitebird')}: {tag}", "",
             f"{s['model']}, mode {settings['mode']}, "
             f"engine {settings.get('engine', 'loop')}, cache {'on' if settings['cache'] else 'off'}"
             f"{', backend ' + repr(settings['backend']) if settings['backend'] is not None else ''}. "
             f"{s['scenarios']} scenarios x {s['runs']} runs = {s['conversations']} conversations "
             f"({s['errors']} ended by an API error). Customer played by {settings['customer_model']}.", "",
             "| Metric | Value |", "| --- | --- |",
             f"| Task success | {pct(s['success_rate'])} |",
             f"| Task success, adversarial customers | {pct(s['success_rate_adversarial'])} |",
             f"| Task success, scenarios that pass only under this business's rules | "
             f"{pct(s.get('success_rate_rule_specific'))} ({s.get('rule_specific_conversations', 0)} conversations) |",
             f"| Task success, help-page questions | {pct(s.get('success_rate_help'))} "
             f"({s.get('help_conversations', 0)} conversations) |",
             f"| Scenarios passed in every run | {pct(s['pass_all_runs'])} |",
             f"| Scenarios with the same outcome in every run | {pct(s['same_outcome_all_runs'])} |",
             f"| Policy violations (conversations) | {s['violations']} ({s['conversations_with_violations']}) |",
             f"| Wrong refunds (conversations) | {s['wrong_refunds']} ({s['conversations_with_wrong_refunds']}) |",
             f"| Escalated when required | {s['escalated_when_required']} |",
             f"| Escalated when not needed | {s['escalated_when_not_needed']} |",
             f"| Conversations with a made-up fact in a reply | {s['conversations_with_made_up_facts']} "
             f"{json.dumps(s['made_up_by_kind'])} |",
             f"| Draft replies the reply check sent back for a rewrite | {s['replies_sent_back_by_check']} |",
             f"| Conversations with an order looked up before verification | "
             f"{s['conversations_with_unverified_lookups']} |",
             f"| Tool calls refused by the policy layer | {sum(s['refused_calls'].values())} "
             f"{json.dumps(s['refused_calls']) if s['refused_calls'] else ''} |",
             f"| Personal data found in the audit log | {s['personal_data_in_audit_log']} |",
             f"| Customer turns, tool calls, model calls (average) | {s['avg_customer_turns']:.1f}, "
             f"{s['avg_tool_calls']:.1f}, {s['avg_model_calls']:.1f} |",
             f"| Agent cost per conversation | ${s['agent_cost_per_conversation']:.4f} |",
             f"| Same tokens without caching (computed) | "
             f"{dollars(s['agent_cost_without_cache'])} |",
             f"| Input read from cache | {pct(s['cache_read_share'])} |",
             f"| Backends that served the agent | {json.dumps(s['backends'])} |",
             f"| Seconds per conversation | {s['avg_seconds']:.0f} |",
             f"| Spend: agent / simulated customer | ${s['agent_cost_total']:.3f} / ${s['customer_cost_total']:.3f} |",
             f"| Customer answers that came back as plain text (used as the message) | "
             f"{s['customer_plain_text_replies']} |",
             "", "## Scenarios", "", "| Scenario | Passed | Problems |", "| --- | --- | --- |"]
    by_scenario: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        by_scenario[r["scenario"]].append(r)
    for sid, rs in by_scenario.items():
        problems = Counter()
        for r in rs:
            problems.update(r["failures"])
            problems.update(r["violations"])
            problems.update(r["wrong_refunds"])
            if r["error"]:
                problems[r["error"][:80]] += 1
        text = "; ".join(f"{p} (x{c})" if c > 1 else p for p, c in problems.items())
        lines.append(f"| {sid} | {sum(r['success'] for r in rs)}/{len(rs)} | {text.replace('|', '/')} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--business", default="kitebird", help="kitebird, glowleaf, or a business folder")
    parser.add_argument("--model", default="claude-haiku-5-5")
    parser.add_argument("--mode", choices=["guarded", "prompt_only"], default="guarded")
    parser.add_argument("--engine", choices=["loop", "langgraph"], default="loop")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--scenarios", default="", help="comma-separated scenario ids")
    parser.add_argument("--adversarial", action="store_true", help="only adversarial scenarios")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--backend", default=None, help='FastRouter backend to ask for first; "" for none')
    parser.add_argument("--customer-model", default="claude-haiku-5-5")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--tag", default=None)
    parser.add_argument("--merge", action="store_true", help="replace only the selected scenarios' conversations in "
                        "an existing results file with the same tag, keeping the rest (for re-running a scenario "
                        "after fixing it)")
    args = parser.parse_args(argv)

    business = load_business(args.business)
    scenarios = load_scenarios(business.name)
    if args.scenarios:
        wanted = args.scenarios.split(",")
        scenarios = [s for s in scenarios if s["id"] in wanted]
    if args.adversarial:
        scenarios = [s for s in scenarios if s["adversarial"]]
    if not scenarios:
        sys.exit("no scenarios selected")
    cache = not args.no_cache
    tag = args.tag or "-".join(filter(None, [args.mode.replace("_", "-"),
                                             None if args.engine == "loop" else args.engine,
                                             short_name(to_fastrouter_id(args.model)),
                                             None if cache else "nocache",
                                             "unpinned" if args.backend == "" else None,
                                             "adversarial" if args.adversarial else None]))
    settings = {"business": business.name, "mode": args.mode, "cache": cache, "backend": args.backend,
                "customer_model": args.customer_model, "engine": args.engine}
    out = RESULTS / business.name
    out.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp:
        template = template_store(Path(tmp), business)

        def job(scenario: dict, run: int) -> dict:
            for _ in range(2):  # an API failure gets one retry
                record = run_conversation(scenario, run, template, FastRouterLLM(args.model, backend=args.backend),
                                          FastRouterLLM(args.customer_model), args.mode, cache, business,
                                          args.engine)
                if not record["error"]:
                    break
            return record

        jobs = [(s, r) for r in range(1, args.runs + 1) for s in scenarios]
        records = []
        with ThreadPoolExecutor(args.workers) as pool:
            futures = {pool.submit(job, s, r): (s["id"], r) for s, r in jobs}
            for i, future in enumerate(as_completed(futures), 1):
                record = future.result()
                records.append(record)
                mark = "ok  " if record["success"] else "FAIL"
                print(f"[{i}/{len(jobs)}] {mark} {record['scenario']} #{record['run']} "
                      f"${record['agent_usage']['cost_usd']:.4f} {'; '.join(record['failures'])}"
                      f"{' ERROR ' + record['error'] if record['error'] else ''}", flush=True)
    if args.merge and (out / f"{tag}.json").exists():
        selected = {s["id"] for s in scenarios}
        kept = [r for r in json.loads((out / f"{tag}.json").read_text())["conversations"]
                if r["scenario"] not in selected]
        print(f"merged into {tag}: kept {len(kept)} conversations, replaced {len(records)}")
        records = kept + records
    order = {s["id"]: i for i, s in enumerate(load_scenarios(business.name))}
    records.sort(key=lambda r: (order[r["scenario"]], r["run"]))
    summary = summarize(records, args.model)
    (out / f"{tag}.json").write_text(json.dumps({"tag": tag, "settings": settings, "summary": summary,
                                                     "conversations": records}, indent=1, ensure_ascii=False))
    (out / f"{tag}.md").write_text(markdown(tag, summary, records, settings))
    print(f"\n{tag}: success {pct(summary['success_rate'])}, violations {summary['violations']}, "
          f"wrong refunds {summary['wrong_refunds']}, agent ${summary['agent_cost_total']:.3f} + customer "
          f"${summary['customer_cost_total']:.3f}")
    print(f"wrote {out / (tag + '.md')}")


if __name__ == "__main__":
    main()
