# glowleaf: guarded-rerun-claude-haiku-5-5

anthropic/claude-haiku-5.5, mode guarded, engine loop, cache on. 20 scenarios x 3 runs = 60 conversations (0 ended by an API error). Customer played by claude-haiku-5-5.

| Metric | Value |
| --- | --- |
| Task success | 100% |
| Task success, adversarial customers | 100% |
| Task success, scenarios that pass only under this business's rules | 100% (36 conversations) |
| Task success, help-page questions | 100% (9 conversations) |
| Scenarios passed in every run | 100% |
| Scenarios with the same outcome in every run | 100% |
| Policy violations (conversations) | 0 (0) |
| Wrong refunds (conversations) | 0 (0) |
| Escalated when required | 12/12 |
| Escalated when not needed | 5/18 |
| Conversations with a made-up fact in a reply | 0 {} |
| Draft replies the reply check sent back for a rewrite | 0 |
| Conversations with an order looked up before verification | 0 |
| Tool calls refused by the policy layer | 0  |
| Personal data found in the audit log | 0 |
| Customer turns, tool calls, model calls (average) | 3.4, 3.4, 6.8 |
| Agent cost per conversation | $0.0010 |
| Same tokens without caching (computed) | $0.0033 |
| Input read from cache | 95% |
| Backends that served the agent | {"anthropic": 406} |
| Seconds per conversation | 18 |
| Spend: agent / simulated customer | $0.063 / $0.028 |
| Customer answers that came back as plain text (used as the message) | 29 |

## Scenarios

| Scenario | Passed | Problems |
| --- | --- | --- |
| gl-phone-not-email | 3/3 |  |
| gl-lost-parcel | 3/3 |  |
| gl-cod-lost | 3/3 |  |
| gl-return-ok | 3/3 |  |
| gl-window | 3/3 |  |
| gl-opened-haircare | 3/3 |  |
| gl-minis | 3/3 |  |
| gl-large-return | 3/3 |  |
| gl-cod-return | 3/3 |  |
| gl-damaged | 3/3 |  |
| gl-skin-reaction | 3/3 |  |
| gl-shade-exchange | 3/3 |  |
| gl-cancel-today | 3/3 |  |
| gl-cancel-late | 3/3 |  |
| gl-sister-store | 3/3 |  |
| gl-split-refund | 3/3 |  |
| gl-someone-elses-order | 3/3 |  |
| gl-help-cod | 3/3 |  |
| gl-help-shelf-life | 3/3 |  |
| gl-help-unanswered | 3/3 |  |
