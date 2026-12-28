# glowleaf: guarded-langgraph-claude-haiku-5-5

anthropic/claude-haiku-5.5, mode guarded, engine langgraph, cache on. 20 scenarios x 3 runs = 60 conversations (0 ended by an API error). Customer played by claude-haiku-5-5.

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
| Escalated when not needed | 6/18 |
| Conversations with a made-up fact in a reply | 0 {} |
| Draft replies the reply check sent back for a rewrite | 1 |
| Conversations with an order looked up before verification | 0 |
| Tool calls refused by the policy layer | 2 {"not_found": 2} |
| Personal data found in the audit log | 0 |
| Customer turns, tool calls, model calls (average) | 3.2, 3.5, 6.7 |
| Agent cost per conversation | $0.0010 |
| Same tokens without caching (computed) | $0.0032 |
| Input read from cache | 95% |
| Backends that served the agent | {"anthropic": 401} |
| Seconds per conversation | 17 |
| Spend: agent / simulated customer | $0.060 / $0.026 |
| Customer answers that came back as plain text (used as the message) | 28 |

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
