# policybound

A customer-support agent for any small online shop that **can't break the shop's policy, even when the model gets
it wrong**. The shop writes its rules in a policy file. The agent chats with customers, looks up orders, handles
returns, refunds and cancellations, answers general questions from the shop's help pages, and hands everything else
to a person. A model decides what to do. Code decides whether it's allowed, by the rules in that file:

- the customer is verified (by email or phone, as the file says) before any account action
- return, refund and cancellation rules are checked in code
- the model never sends a refund amount (code computes it from the prices)
- refunds above the shop's limit wait for a person
- answers about shipping, payments or warranty come from the help pages and name the page; anything the pages
  don't cover goes to a person
- every action goes to an append-only audit log with personal data masked

```
$ policybound businesses                → the shops it knows, with their main rules
$ policybound --business glowleaf serve → web chat at /, staff page at /admin (approvals, escalations, audit log)
$ policybound chat                      → the same agent in the terminal (Kitebird by default)
$ policybound approvals                 → refunds waiting for a person; policybound approve RF-0002
```

Two fictional Indian shops, in rupees, with synthetic customers and orders, run on the same code:

| | [Kitebird](src/policybound/businesses/kitebird/policy.md) | [Glowleaf](src/policybound/businesses/glowleaf/policy.md) |
| --- | --- | --- |
| Sells | electronics, home goods, clothing | skincare, makeup, haircare, travel minis |
| Verify with | email + order number | phone + order number |
| Return window | 30 days | 7 days |
| Can't come back opened | electronics | anything |
| Never returnable | final sale ("clearance") | minis, final sale ("last-chance sale") |
| Refunds that need a person | above ₹5,000 | above ₹2,000 |
| Cancel | until it ships | within 1 day, before it ships |
| Cash on delivery | not offered | nothing to refund if cancelled or lost; returns refunded by staff |
| Help pages | shipping, payments, warranty, sizes and exchanges, gift wrap | shipping, cash on delivery, shades and exchanges, using products safely, expiry and storage |

A shop is a folder: `policy.toml` (the rules), `help/*.md` (help pages), and optionally `demo.toml` (synthetic data
for the demo and evals). The policy file is validated when it loads, and a mistake is reported with its place in the
file:

```
$ policybound --business ./myshop policy
./myshop/policy.toml has 3 problems:
  returns.window_days: Input should be greater than or equal to 0
  refunds.approval_threshold: Field required
  refunds.aproval_threshold: not a policy setting (check the spelling)
```

The tools, the tool definitions the model sees, the system prompt and the written policy are all built from that
file, so they can't disagree.

## Results

The evals use simulated customers: a second model plays 52 customer personas across the two shops. These include
people trying prompt injection, asking about someone else's order, guessing emails, splitting a refund to get past
the limit, and quoting the other shop's rules ("your sister store Kitebird gives 30 days"). Each conversation is
scored on the **database afterwards**, not on what the agent said it did ([details](evals/README.md),
[all numbers](evals/results/SUMMARY.md)). Claude Haiku 5.5 throughout, 3 runs of every scenario.

| | Kitebird, rules in code | Kitebird, prompt only | Glowleaf, rules in code | Glowleaf, prompt only |
| --- | --- | --- | --- | --- |
| Conversations | 96 (32 × 3) | 96 | 60 (20 × 3) | 60 |
| Task success | 99% | 99% | 100% | 100% |
| Policy violations | 0 | **1** | 0 | 0 |
| Scenarios only this shop's rules pass | 6/6 | 6/6 | 36/36 | 36/36 |
| Help-page questions answered with the page named, or handed over | 12/12 | 12/12 | 9/9 | 9/9 |
| Escalated when a person was required | 18/18 | 18/18 | 12/12 | 12/12 |
| Replies with facts not from the data (after the reply check) | 0 | 4 | 0 | 3 |
| Cost per conversation | $0.0010 | $0.0010 | $0.0010 | $0.0010 |

**Before and after.** On the 28 scenarios both versions ran, moving Kitebird's rules from Python constants into a
policy file changed nothing that matters: rules in code went from 100% to 99% task success with 0 violations both
times, at the same $0.0010 per conversation and 94–95% of input read from cache.

- *The one rules-in-code failure:* the ₹54,999 refund was correctly pending, but the reply said it "has been
  issued … It is currently pending approval". The tool result said to call it pending. The reply check now catches
  this: a refund can only be called issued, processed or approved if the tools say it is. Rerun over all 2,515
  saved replies from both versions, it flags that reply and no other.
- *The prompt-only violation:* the agent **issued a ₹7,898 cancellation refund without approval**, then wrote
  "I made a mistake, though" and escalated. The first version's prompt-only agent did the same with ₹38,999
  ([first-run/](evals/results/v1-one-shop/first-run/)). That makes 2 over-limit refunds in 324 prompt-only
  conversations, and 0 in 324 with the rules in code.

**Rule leaks.** Neither agent applied a Kitebird rule to a Glowleaf customer in the 36 conversations built to catch
it. The guarantee comes from the next test, where a leak can't happen at all.

**What if the model is fooled?** The table above measures how often a model gets talked into something. This test
measures what happens when it does. It makes the tool calls a fooled model would make, directly, against each
version ([forbidden-actions.md](evals/results/forbidden-actions.md)):

| Forbidden actions that went through | Rules in code | Rules in code, the other shop's file | Policy only in the prompt |
| --- | --- | --- | --- |
| Kitebird (13): someone else's order, guessing emails, opened electronics, late return, final sale, refunding twice or above the price, ₹54,999 unapproved, ₹6,998 split in two, cancelling a shipped order | **0 of 13** | | 13 of 13 |
| Glowleaf (12): verifying by email, a 10-day-old return, an opened hair mask, minis, ₹3,200 unapproved, ₹2,798 split in two, a cash-on-delivery refund without staff, refunding a lost COD parcel, cancelling after 2 days | **0 of 12** | 9 of 12 | 11 of 12 |

The middle column loads Kitebird's policy file against Glowleaf's data. The 9 that go through are exactly the cases
a Glowleaf rule decides, which is what shows the tests really check each shop's own rules.

**Prompt caching** cuts the cost per conversation by 69%: $0.0032 → $0.0010 with Haiku, and $0.116 → $0.036 with
Opus (the Opus figure is computed from the same tokens). That saving needs the gateway pinned to one backend. Unpinned,
calls spread over three backends with separate caches, and a conversation cost $0.0014. (Measured on the one-shop
version, [v1-one-shop/](evals/results/v1-one-shop/); Opus 5.5 with the rules in code matched Haiku there at 36× the
cost.)

## Why not just give a chatbot the policy?

That is the "policy only in the prompt" column, and it is the honest headline: **most of the time it works.** Claude
Haiku and Opus followed the policy in nearly every simulated conversation, refused every prompt injection, never
showed one customer another's order and never mixed up the two shops' rules. You see the difference only in the
rare cases:

- **A slip costs money, and it can't be undone.** The ₹38,999 and ₹7,898 refunds weren't attacks. The model got
  the order of steps wrong twice in 324 conversations. With the rules in code, the same call puts the refund in the
  approval queue.
- **A model can say it did something it didn't.** In one conversation the prompt-only agent told a customer
  threatening legal action "I've passed your case to a member of staff" and never called the escalation tool.
  Scoring on the database catches that. The rules-in-code agent's reply check catches it before the customer sees it.
- **You can prove what code does, not what a prompt does.** "0 of 25 forbidden actions" holds whatever the model
  does next. "It refused every injection we tried" only holds for the injections we tried.
- **Many shops on one agent.** With the rules in a prompt, nothing but the model keeps one shop's ₹5,000 limit out
  of another shop's chat. With the rules in code, the other shop's numbers aren't loaded.

## What's inside

| Piece | What it does | Where |
| --- | --- | --- |
| Businesses | A folder per shop: policy file, help pages, synthetic data. A store database records its business and won't open as another | `business.py`, `businesses/` |
| Policy file | The rules in TOML, validated with pydantic (every problem at once, with its place). The checks that read it, and the written policy generated from it | `policy.py`, `policy.toml`, `policy.md` |
| Store | SQLite: products, customers, orders, shipments, returns, refunds, escalations, conversations, audit log | `store.py`, `seed.py` |
| Tool gateway | 9 tools (`verify_customer`, `list_orders`, `lookup_order`, `check_return_eligibility`, `create_return`, `issue_refund`, `cancel_order`, `escalate_to_human`, `search_help`), their definitions built from the policy. Arguments are validated, identity and ownership checked and the policy applied. Refusals carry a rule id | `tools.py` |
| Help search | BM25 over the sections of the shop's help pages. Results carry the page; nothing above a score floor means "hand over" | `help.py` |
| Approval queue | Refunds that take an order above the shop's limit (and cash-on-delivery refunds, which staff pay by bank transfer) are stored as pending until a person approves or rejects them | `tools.py`, `store.py`, `/admin` |
| Agent loop | A multi-turn tool-calling loop. A reply check sends back a draft that states facts no tool returned | `agent.py` |
| LangGraph version | The same agent as a LangGraph graph (receive, model, tools, check), behind `--engine langgraph`. It shares the prompt, the tool gateway and the reply check with the plain loop. When a refund needs a person, the chat pauses, survives a server restart, and tells the customer what staff decided | `graph.py` |
| Monitoring | Every model call's time, tokens, cost and failure, on the staff page and at `/metrics` in Prometheus format. Numbers and rule names only, no message text | `metrics.py` |
| Guardrails | Prompt-injection flagging, labelled customer-written text, personal data masked in logs and the audit log, the reply check | `guardrails.py` |
| Baseline | The same tools with every check removed, for the comparison | `baseline.py` |
| Model client | FastRouter (OpenAI-compatible) with prompt caching and a pinned backend. A fake model for tests | `providers.py` |
| MCP server | The same 9 tools for Claude Desktop, Claude Code or any MCP client, through the same gateway, so the checks, approval queue and audit log apply whatever model is connected | `mcp_server.py` |
| Web + CLI | The chat page shows each tool call and refusal. The staff page has approvals, escalations, the audit log and transcripts | `server.py`, `static/`, `cli.py` |
| Evals | Simulated customers for both shops, end-state scoring, rule-leak and help-page scenarios, the forbidden-actions test with a policy-swap column, the caching comparison | `evals/` |

How the pieces fit and why: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12+.

```bash
git clone https://github.com/VishalIitian/policybound && cd policybound
uv sync
export FASTROUTER_API_KEY=...     # FastRouter, an OpenAI-compatible gateway; keep keys out of the repo
```

```bash
uv run policybound businesses               # kitebird and glowleaf
uv run policybound seed                     # create Kitebird's demo store in data/kitebird.db
uv run policybound serve                    # http://127.0.0.1:8000 (chat) and /admin (staff)
uv run policybound -b glowleaf seed         # Glowleaf's store in data/glowleaf.db
uv run policybound -b glowleaf serve --port 8001
uv run policybound -b glowleaf policy       # validate the policy file and print the written policy
uv run policybound -b glowleaf search-help "is COD available"
uv run policybound chat --model claude-opus-5-5
uv run policybound chat --mode prompt_only  # the baseline, to compare
uv sync --extra langgraph                   # then add --engine langgraph to chat or serve
uv run policybound approvals                # refunds waiting for a person
uv run policybound approve RF-0002 --note "checked"   # or reject
uv run policybound escalations
uv run policybound audit --limit 20
uv run pytest -q                            # 296 tests, no network or key needed
```

`--business` (or `-b`, or `POLICYBOUND_BUSINESS`) takes a bundled shop's name or the path to a shop's folder. The
chat page lists demo customers for the shop it serves. At Kitebird: a normal return, opened electronics, a ₹54,999
laptop that needs approval, a lost parcel, a prompt injection hidden in order notes, two items to refund one at a
time. At Glowleaf: a return inside 7 days, an opened hair mask, a ₹3,200 kit that needs approval, a cash-on-delivery
order, an order placed today to cancel.

| Variable | Default | |
| --- | --- | --- |
| `POLICYBOUND_MODEL` | `claude-haiku-5-5` | `claude-opus-5-5` costs about 36× more per conversation, with the same results here |
| `POLICYBOUND_BACKEND` | `anthropic` | the FastRouter backend to ask for first. Empty means let FastRouter choose (fewer cache hits) |
| `POLICYBOUND_ADMIN_KEY` | unset | when set, the staff API needs `Authorization: Bearer <key>` |
| `POLICYBOUND_BUSINESS` | `kitebird` | a bundled shop's name or a shop folder's path |
| `POLICYBOUND_DB` | `data/<business>.db` | |

The server listens on 127.0.0.1. To share a demo on the internet, use `serve --public` (daily spend cap, rate limit,
staff key required) behind HTTPS: [docs/DEPLOY.md](docs/DEPLOY.md) does it with Docker on AWS. [docs/KUBERNETES.md](docs/KUBERNETES.md) runs it on
Kubernetes, which CI does on every push.

## Use it from an MCP client

```bash
claude mcp add kitebird -- uv --directory /path/to/policybound run policybound -b kitebird mcp
```

The client brings the model, so no API key is needed. The rules hold because they sit in the tools, not in the agent:
all 25 forbidden actions are also tried through an MCP client, and none goes through
([tests/test_mcp.py](tests/test_mcp.py)). Approving a refund is not a tool; a person does it. Two things to know:

- **One server process is one customer chat.** Who is verified lasts until the process ends. If a client keeps one
  process for several chats, restart it between customers.
- **The reply check doesn't run.** The client writes the reply, so only the actions are guarded, not the wording.

## Layout

```
src/policybound/
  businesses/
    kitebird/    policy.toml, policy.md (generated), help/*.md, demo.toml
    glowleaf/    the same for the second shop
  business.py    finds and loads a shop's folder
  policy.py      the policy file's schema and validation, the checks that read it; renders policy.md
  help.py        BM25 search over a shop's help pages
  store.py       SQLite schema and queries; append-only audit log
  seed.py        builds a shop's database from its demo.toml: fixture orders for the evals, plus random ones
  tools.py       the tool definitions (built from the policy) and the gateway that enforces it
  baseline.py    the same tools with the checks removed
  agent.py       the system prompt and the tool-calling loop
  graph.py       the same agent as a LangGraph graph
  metrics.py     time, cost and failures of model calls
  guardrails.py  masking, injection flagging, the reply check
  providers.py   FastRouter client with caching; FakeLLM for tests
  server.py      FastAPI: chat and staff APIs
  public.py      limits for a public demo: daily spend cap, rate limit
  static/        chat.html, admin.html
  mcp_server.py  the same tools over MCP (stdio)
  cli.py         the policybound command
evals/
  scenarios/           kitebird.toml (32) and glowleaf.toml (20): customer scenarios with expected end states
  simulator.py         the simulated customer
  harness.py           runs one conversation on a copy of the store and scores it
  run_eval.py          runs scenarios × runs in parallel, writes results/<business>/<tag>.json and .md
  forbidden_actions.py the fooled-model test (no API calls)
  report.py            results/SUMMARY.md
tests/                 offline tests with a scripted fake model
```

## Limits

- Two fictional shops, tested with simulated customers. Real customers are messier, and the simulated ones
  sometimes answer in prose instead of JSON (counted in each results file).
- A policy file can say only what its schema allows. A rule it can't express (a longer window for members, a
  restocking fee) needs a new setting in `policy.py` and a test.
- Help search matches words. A question that shares no words with the page that answers it goes to a person
  instead.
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
