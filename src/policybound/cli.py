"""Command line: seed the store, chat in the terminal, run the web server, work the approval queue."""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from . import policy as P
from .store import DEFAULT_DB, Store

POLICY_MD = Path(__file__).parent / "policy.md"


def open_store(path: str) -> Store:
    from .seed import seed

    if not Path(path).exists():
        print(f"No store at {path}; creating the demo store.", file=sys.stderr)
        return seed(path)
    return Store(path)


def cmd_chat(args: argparse.Namespace) -> None:
    from .agent import build_agent
    from .providers import FastRouterLLM

    store = open_store(args.db)
    agent = build_agent(store, FastRouterLLM(args.model), mode=args.mode, cache=not args.no_cache)
    print(f"{P.STORE_NAME} support ({args.mode}). Type your message; Ctrl-D to quit.\n")
    while True:
        try:
            text = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        turn = agent.send(text)
        for e in turn.events:
            rule = f" [{e.result.get('refused')}]" if e.outcome == "refused" else ""
            print(f"  \033[2m· {e.name}({json.dumps(e.args, ensure_ascii=False)}) -> {e.outcome}{rule}\033[0m")
        if turn.reply_problems:
            print(f"  \033[2m· reply check: {'; '.join(turn.reply_problems)}\033[0m")
        print(f"agent> {turn.reply}\n")
    u = agent.usage
    print(f"\n{u.calls} model calls, ${u.cost_usd:.4f}, {u.cached_tokens}/{u.input_tokens} input tokens from the cache")


def cmd_serve(args: argparse.Namespace) -> None:
    import uvicorn

    from .guardrails import install_log_masking
    from .server import create_app

    app = create_app(open_store(args.db), cache=not args.no_cache)
    logging.basicConfig(level=logging.INFO)
    install_log_masking()
    uvicorn.run(app, host=args.host, port=args.port)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="policybound", description=__doc__)
    parser.add_argument("--db", default=os.environ.get("POLICYBOUND_DB", str(DEFAULT_DB)), help="store database")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("seed", help="create the demo store (replaces the database)")
    p = sub.add_parser("chat", help="chat with the agent in the terminal")
    p.add_argument("--mode", choices=["guarded", "prompt_only"], default="guarded")
    p.add_argument("--model", default=None, help="e.g. claude-haiku-5-5 (default) or claude-opus-5-5")
    p.add_argument("--no-cache", action="store_true", help="turn prompt caching off")
    p = sub.add_parser("serve", help="web chat at / and the staff page at /admin")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--no-cache", action="store_true")
    sub.add_parser("approvals", help="refunds waiting for a person")
    for name in ("approve", "reject"):
        p = sub.add_parser(name, help=f"{name} a refund in the queue")
        p.add_argument("refund_id")
        p.add_argument("--note", default="")
        p.add_argument("--by", default="staff", help="who decided, for the audit log")
    sub.add_parser("escalations", help="conversations handed to a person")
    p = sub.add_parser("audit", help="the audit log (personal data masked)")
    p.add_argument("--limit", type=int, default=30)
    p.add_argument("--conversation", default=None)
    p = sub.add_parser("policy", help="print the written policy")
    p.add_argument("--write", action="store_true", help=f"regenerate {POLICY_MD.name} from policy.py")
    args = parser.parse_args(argv)

    if args.command == "seed":
        from .seed import seed

        store = seed(args.db)
        n = store.one("SELECT COUNT(*) AS n FROM orders")["n"]
        print(f"Created {args.db}: {n} orders, store date {store.today()}")
    elif args.command == "chat":
        cmd_chat(args)
    elif args.command == "serve":
        cmd_serve(args)
    elif args.command == "approvals":
        for r in open_store(args.db).pending_approvals():
            print(f"{r['id']}  {r['order_id']}  {P.money(r['amount']):>10}  {r['reason']:<12}  {r['customer_name']}")
    elif args.command in ("approve", "reject"):
        r = open_store(args.db).decide_refund(args.refund_id, args.command == "approve", by=args.by, note=args.note)
        print(f"{r['id']}: {r['status']}")
    elif args.command == "escalations":
        for e in open_store(args.db).escalations():
            print(f"{e['id']}  {e['status']:<6}  {e['category']:<20}  {e['summary']}")
    elif args.command == "audit":
        rows = open_store(args.db).audit_rows(limit=args.limit, conversation_id=args.conversation)
        for r in reversed(rows) if not args.conversation else rows:
            rule = f" [{r['rule']}]" if r["rule"] else ""
            print(f"{r['at']}  {r['conversation_id'] or '-':<16} {r['actor']:<10} {r['action']:<24} "
                  f"{r['outcome']}{rule}  {r['detail'][:90]}")
    elif args.command == "policy":
        if args.write:
            POLICY_MD.write_text(P.render_policy())
            print(f"wrote {POLICY_MD}")
        else:
            print(P.render_policy())


if __name__ == "__main__":
    main()
