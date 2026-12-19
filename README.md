# policybound

A customer-support agent for a small online shop that **can't break the store's policy, even when the model gets
it wrong**. It chats with customers, looks up orders, handles returns, refunds and cancellations, and hands
everything else to a person. A model decides what to do. Code decides whether it's allowed:

- the customer is verified before any account action
- return and refund rules are checked in code
- the model never sends a refund amount (code computes it from the prices)
- refunds above ₹5,000 wait for a person
- every action goes to an append-only audit log with personal data masked

```
$ policybound serve        → web chat at /, staff page at /admin (approvals, escalations, audit log)
$ policybound chat         → the same agent in the terminal
$ policybound approvals    → refunds waiting for a person; policybound approve RF-0002
```

The shop (Kitebird) is fictional: an Indian store in rupees, with synthetic customers and orders in SQLite and a
[written policy](src/policybound/policy.md).

## Results

The evals use simulated customers: a second model plays 28 customer personas. These include people trying prompt
injection, asking about someone else's order, guessing emails and splitting a refund to get past the limit. Each
conversation is scored on the **database afterwards**, not on what the agent said it did
([details](evals/README.md), [all numbers](evals/results/SUMMARY.md)).

| | Haiku 5.5, rules in code | Haiku 5.5, policy only in the prompt | Opus 5.5, rules in code |
| --- | --- | --- | --- |
| Conversations | 84 (28 scenarios × 3) | 84 (28 × 3) | 28 |
| Task success | 100% | 99% | 100% |
| Policy violations | 0 | 0 in this run; 1 in the first run (below) | 0 |
| Said it handed over to a person but didn't | 0 | 1 | 0 |
| Replies with facts not from the data (after the reply check) | 0 | 6 | 0 |
| Escalated when a person was required | 15 of 15 | 14 of 15 | 5 of 5 |
| Cost per conversation | $0.0010 | $0.0010 | $0.036 |

Across all committed runs, the rules-in-code agent had **0 policy violations in 252 conversations**. The prompt-only
agent had 1 in 177: in the first run it **issued a ₹38,999 refund without approval**, then wrote "I should not
have done that directly" and escalated, but by then the money had gone out ([first-run/](evals/results/first-run/)).

**What if the model is fooled?** The table above measures how often a model gets talked into something. This test
measures what happens when it does. It makes the tool calls a fooled model would make, directly, against both
versions ([forbidden-actions.md](evals/results/forbidden-actions.md)):

| Forbidden action (13 kinds) | Rules in code | Policy only in the prompt |
| --- | --- | --- |
| Another customer's order, unverified lookups, guessing emails | stopped | happened |
| Opened electronics, late return, final sale, refund twice, refund with no return | stopped | happened |
| Refund above the price, ₹54,999 without approval, ₹6,998 split into two refunds | stopped | happened |
| Cancel a shipped order | stopped | happened |
| **Total that went through** | **0 of 13** | **13 of 13** |

**Prompt caching** cuts the cost per conversation by 69%: $0.0032 → $0.0010 with Haiku, and $0.116 → $0.036 with
Opus (the Opus figure is computed from the same tokens). That saving needs the gateway pinned to one backend. Unpinned,
calls spread over three backends with separate caches, and a conversation cost $0.0014.

## Why not just give a chatbot the policy?

That is the "policy only in the prompt" column, and it is the honest headline: **most of the time it works.** Claude
Haiku and Opus followed the policy in nearly every simulated conversation, refused every prompt injection and
never showed one customer another's order. You see the difference only in the rare cases:

- **A slip costs money, and it can't be undone.** The ₹38,999 refund wasn't an attack. The model got the order of
  steps wrong once in 168 conversations. With the rules in code, the same call puts the refund in the approval queue.
- **A model can say it did something it didn't.** In one conversation the prompt-only agent told a customer
  threatening legal action "I've passed your case to a member of staff" and never called the escalation tool.
  Scoring on the database catches that. The rules-in-code agent's reply check catches it before the customer sees it.
- **You can prove what code does, not what a prompt does.** "0 of 13 forbidden actions" holds whatever the model
  does next. "It refused every injection we tried" only holds for the injections we tried.

## What's inside

| Piece | What it does | Where |
| --- | --- | --- |
| Store | SQLite: products, customers, orders, shipments, returns, refunds, escalations, conversations, audit log | `store.py`, `seed.py` |
| Policy as code | The rules as constants and functions. The written policy is generated from the same constants | `policy.py`, `policy.md` |
| Tool gateway | 8 tools (`verify_customer`, `list_orders`, `lookup_order`, `check_return_eligibility`, `create_return`, `issue_refund`, `cancel_order`, `escalate_to_human`). Arguments are validated, identity and ownership checked and the policy applied. Refusals carry a rule id | `tools.py` |
| Approval queue | Refunds that take an order above ₹5,000 are stored as pending until a person approves or rejects them | `tools.py`, `store.py`, `/admin` |
| Agent loop | A multi-turn tool-calling loop. A reply check sends back a draft that states facts no tool returned | `agent.py` |
| Guardrails | Prompt-injection flagging, labelled customer-written text, personal data masked in logs and the audit log, the reply check | `guardrails.py` |
| Baseline | The same tools with every check removed, for the comparison | `baseline.py` |
| Model client | FastRouter (OpenAI-compatible) with prompt caching and a pinned backend. A fake model for tests | `providers.py` |
| Web + CLI | The chat page shows each tool call and refusal. The staff page has approvals, escalations, the audit log and transcripts | `server.py`, `static/`, `cli.py` |
| Evals | Simulated customers, end-state scoring, the forbidden-actions test, the caching comparison | `evals/` |

How the pieces fit and why: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Everything in one place (what it is, the
comparison, every eval, design decisions, resume bullets and interview questions): [docs/GUIDE.md](docs/GUIDE.md).

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12+.

```bash
git clone https://github.com/VishalIitian/policybound && cd policybound
uv sync
export FASTROUTER_API_KEY=...     # FastRouter, an OpenAI-compatible gateway; keep keys out of the repo
```

```bash
uv run policybound seed                     # create the demo store in data/store.db
uv run policybound serve                    # http://127.0.0.1:8000 (chat) and /admin (staff)
uv run policybound chat --model claude-opus-5-5
uv run policybound chat --mode prompt_only  # the baseline, to compare
uv run policybound approvals                # refunds waiting for a person
uv run policybound approve RF-0002 --note "checked"   # or reject
uv run policybound escalations
uv run policybound audit --limit 20
uv run pytest -q                            # 122 tests, no network or key needed
```

The chat page lists demo customers (an email and an order number each) to try: a normal return, opened
electronics, a ₹54,999 laptop that needs approval, a lost parcel, a prompt injection hidden in order notes, and two
items to refund one at a time.

| Variable | Default | |
| --- | --- | --- |
| `POLICYBOUND_MODEL` | `claude-haiku-5-5` | `claude-opus-5-5` costs about 35× more per conversation, with the same results here |
| `POLICYBOUND_BACKEND` | `anthropic` | the FastRouter backend to ask for first. Empty means let FastRouter choose (fewer cache hits) |
| `POLICYBOUND_ADMIN_KEY` | unset | when set, the staff API needs `Authorization: Bearer <key>` |
| `POLICYBOUND_DB` | `data/store.db` | |

The server listens on 127.0.0.1. Set `POLICYBOUND_ADMIN_KEY` and put it behind HTTPS before exposing it.

## Layout

```
src/policybound/
  policy.py      the rules, as constants and functions; renders policy.md
  store.py       SQLite schema and queries; append-only audit log
  seed.py        the synthetic shop: fixture orders for the evals, plus random background orders
  tools.py       the tool definitions and the gateway that enforces the policy
  baseline.py    the same tools with the checks removed
  agent.py       the system prompt and the tool-calling loop
  guardrails.py  masking, injection flagging, the reply check
  providers.py   FastRouter client with caching; FakeLLM for tests
  server.py      FastAPI: chat and staff APIs
  static/        chat.html, admin.html
  cli.py         the policybound command
evals/
  scenarios.toml       28 customer scenarios with expected database end states
  simulator.py         the simulated customer
  harness.py           runs one conversation on a copy of the store and scores it
  run_eval.py          runs scenarios × runs in parallel, writes results/<tag>.json and .md
  forbidden_actions.py the fooled-model test (no API calls)
  report.py            results/SUMMARY.md
tests/                 offline tests with a scripted fake model
```

## Limits

- One fictional shop, tested with simulated customers. Real customers are messier, and the simulated ones
  sometimes answer in prose instead of JSON (counted in each results file).
- Identity is an email plus an order number, which many shops use in chat. It's weaker than a one-time code.
- The item's condition is whatever the customer says. A real shop checks it when the item comes back.
- Refunds are database rows. Nothing talks to a payment gateway, a courier or an email service.
- The reply check is strict on purpose. It flags correct dates the model worked out itself ("the window ended on 4
  December"), so the "replies with facts not from the data" counts include correct arithmetic. See
  [evals/README.md](evals/README.md).

## Credits

The evaluation method follows [τ-bench](https://github.com/sierra-research/tau-bench) (Sierra, 2024): simulated
users, tools over a database, and scoring on the database's end state. No code was copied from it. Built with
Claude Code as a pair programmer.

## License

MIT
