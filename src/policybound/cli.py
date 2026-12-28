"""Command line: seed a business's store, chat in the terminal, run the web server, work the approval queue.

Every command works on one business (--business, default kitebird, or POLICYBOUND_BUSINESS), with its own database
(data/<business>.db unless --db or POLICYBOUND_DB says otherwise).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from pathlib import Path

from . import policy as P
from .business import DEFAULT_BUSINESS, Business, available, load_business
from .policy import PolicyError
from .store import Store


def open_store(path: str, business: Business) -> Store:
    from .seed import seed

    if not Path(path).exists():
        print(f"No store at {path}; creating {business.policy.name}'s demo store.", file=sys.stderr)
        return seed(path, business)
    store = Store(path)
    if store.business() != business.name:
        sys.exit(f"{path} holds {store.business()}'s data, not {business.name}'s. Use --business "
                 f"{store.business()}, or another --db.")
    return store


def cmd_chat(args: argparse.Namespace) -> None:
    from .agent import build_agent
    from .providers import FastRouterLLM

    store = open_store(args.db, args.biz)
    agent = build_agent(store, FastRouterLLM(args.model), mode=args.mode, cache=not args.no_cache, business=args.biz,
                        engine=args.engine)
    print(f"{args.biz.policy.name} support ({args.mode}). Type your message; Ctrl-D to quit.\n")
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
    from .public import PublicConfig
    from .server import create_app

    try:
        store = open_store(args.db, args.biz)
        checkpointer = None
        if args.engine == "langgraph" and not args.public:  # the public demo wipes its data, so it saves no chats
            from .graph import saved_chats

            checkpointer = saved_chats(store.path.with_name(f"{store.path.stem}-chats.db"))
        app = create_app(store, cache=not args.no_cache, business=args.biz, engine=args.engine,
                         public=PublicConfig.from_env() if args.public else None, checkpointer=checkpointer)
    except ValueError as e:
        sys.exit(str(e))
    logging.basicConfig(level=logging.INFO)
    install_log_masking()
    # behind a proxy the visitor's address is in X-Forwarded-For; trusted only then, or anyone could fake one
    uvicorn.run(app, host=args.host, port=args.port, proxy_headers=args.behind_proxy,
                forwarded_allow_ips="*" if args.behind_proxy else None)


def add_engine(p: argparse.ArgumentParser) -> None:
    p.add_argument("--engine", choices=["loop", "langgraph"], default="loop",
                   help="the plain agent loop, or the same agent as a LangGraph graph (needs the langgraph extra)")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="policybound", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--business", "-b", default=os.environ.get("POLICYBOUND_BUSINESS", DEFAULT_BUSINESS),
                        help=f"one of {', '.join(available())}, or a folder with a policy.toml")
    parser.add_argument("--db", default=os.environ.get("POLICYBOUND_DB"), help="store database "
                        "(default data/<business>.db)")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("businesses", help="list the businesses and their main rules")
    sub.add_parser("seed", help="create the business's demo store (replaces the database)")
    p = sub.add_parser("chat", help="chat with the agent in the terminal")
    p.add_argument("--mode", choices=["guarded", "prompt_only"], default="guarded")
    add_engine(p)
    p.add_argument("--model", default=None, help="e.g. claude-haiku-5-5 (default) or claude-opus-5-5")
    p.add_argument("--no-cache", action="store_true", help="turn prompt caching off")
    p = sub.add_parser("serve", help="web chat at / and the staff page at /admin")
    add_engine(p)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--public", action="store_true", help="limits for a demo on the internet: daily spend cap, rate "
                   "limit, staff key required, no baseline mode")
    p.add_argument("--behind-proxy", action="store_true", help="trust X-Forwarded-For; only when nothing but your "
                   "own proxy can reach this port")
    p.add_argument("--no-cache", action="store_true")
    sub.add_parser("mcp", help="run the MCP server over stdio, for one customer chat")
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
    p = sub.add_parser("policy", help="check the policy file and print the written policy")
    p.add_argument("--write", action="store_true", help="regenerate the business's policy.md from its policy.toml")
    p = sub.add_parser("search-help", help="search the business's help pages, as the agent's search_help tool does")
    p.add_argument("query")
    args = parser.parse_args(argv)
    try:
        args.biz = load_business(args.business)
    except PolicyError as e:
        sys.exit(str(e))
    args.db = args.db or str(args.biz.default_db)

    if args.command == "businesses":
        for name in available():
            p = load_business(name).policy
            print(f"{name:<10} {p.name}: {p.returns.window_days}-day returns, approval above {P.money(p.limit)}, "
                  f"verify by {p.verification.method}, {len(load_business(name).help)} help sections")
    elif args.command == "seed":
        from .seed import seed

        Path(args.db).parent.mkdir(parents=True, exist_ok=True)
        store = seed(args.db, args.biz)
        n = store.one("SELECT COUNT(*) AS n FROM orders")["n"]
        print(f"Created {args.db} for {args.biz.policy.name}: {n} orders, store date {store.today()}")
    elif args.command == "chat":
        cmd_chat(args)
    elif args.command == "serve":
        cmd_serve(args)
    elif args.command == "mcp":
        from .mcp_server import run

        run(open_store(args.db, args.biz), args.biz)
    elif args.command == "approvals":
        for r in open_store(args.db, args.biz).pending_approvals():
            print(f"{r['id']}  {r['order_id']}  {P.money(r['amount']):>10}  {r['reason']:<12}  {r['customer_name']}")
    elif args.command in ("approve", "reject"):
        store = open_store(args.db, args.biz)
        r = store.decide_refund(args.refund_id, args.command == "approve", by=args.by, note=args.note)
        print(f"{r['id']}: {r['status']}")
    elif args.command == "escalations":
        for e in open_store(args.db, args.biz).escalations():
            print(f"{e['id']}  {e['status']:<6}  {e['category']:<20}  {e['summary']}")
    elif args.command == "audit":
        rows = open_store(args.db, args.biz).audit_rows(limit=args.limit, conversation_id=args.conversation)
        for r in reversed(rows) if not args.conversation else rows:
            rule = f" [{r['rule']}]" if r["rule"] else ""
            print(f"{r['at']}  {r['conversation_id'] or '-':<16} {r['actor']:<10} {r['action']:<24} "
                  f"{r['outcome']}{rule}  {r['detail'][:90]}")
    elif args.command == "policy":
        if args.write:
            args.biz.policy_md.write_text(args.biz.policy.render())
            print(f"wrote {args.biz.policy_md}")
        else:
            print(args.biz.policy.render())
    elif args.command == "search-help":
        results = args.biz.help.search(args.query)
        for r in results:
            print(f"{r['score']:>5}  {r['source']}\n       {r['text'][:200]}")
        if not results:
            print("Nothing in the help pages answers that; the agent would hand it to a person.")


if __name__ == "__main__":
    main()
