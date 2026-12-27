"""Monitoring: every model call (time, tokens, cost, failure) and every turn (tool refusals, replies sent back).

Kept in its own small database next to the store, so resetting the demo data doesn't erase it. The staff page shows
the last days (`summary`), and /metrics gives the totals to Prometheus (`prometheus`). No message text or customer
data is stored here, only numbers, conversation ids and rule names.
"""

from __future__ import annotations

import math
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .agent import Turn
from .providers import LLM, Usage, to_fastrouter_id

BUCKETS = (0.5, 1, 2, 3, 5, 10, 20, 60)  # seconds

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    at TEXT NOT NULL, conversation_id TEXT, model TEXT NOT NULL, outcome TEXT NOT NULL, seconds REAL NOT NULL,
    input_tokens INTEGER NOT NULL, cached_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL,
    cost_usd REAL NOT NULL);
CREATE TABLE IF NOT EXISTS turns (
    at TEXT NOT NULL, conversation_id TEXT NOT NULL, engine TEXT NOT NULL, seconds REAL NOT NULL,
    tool_calls INTEGER NOT NULL, refused TEXT NOT NULL, sent_back INTEGER NOT NULL, flagged INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS calls_at ON calls(at);
CREATE INDEX IF NOT EXISTS turns_at ON turns(at);
"""


def percentile(values: list[float], p: float) -> float | None:
    """Nearest rank: a value that really occurred, not one in between."""
    return sorted(values)[max(0, math.ceil(p * len(values)) - 1)] if values else None


class Metrics:
    def __init__(self, path: str | Path, now: Callable[[], datetime] | None = None):
        self.now = now or (lambda: datetime.now(UTC))
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def _write(self, sql: str, values: tuple) -> None:
        with self.lock:
            self.conn.execute(sql, (self.now().isoformat(timespec="seconds"), *values))

    def _rows(self, sql: str, args: tuple = ()) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def call(self, model: str, outcome: str, seconds: float, usage: Usage, conversation_id: str | None) -> None:
        self._write("INSERT INTO calls VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (conversation_id, to_fastrouter_id(model), outcome, seconds, usage.input_tokens,
                     usage.cached_tokens, usage.output_tokens, usage.cost_usd))

    def turn(self, conversation_id: str, engine: str, seconds: float, turn: Turn) -> None:
        refused = ",".join(e.result["refused"] for e in turn.events if "refused" in e.result)
        self._write("INSERT INTO turns VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (conversation_id, engine, seconds, len(turn.events), refused, bool(turn.reply_problems),
                     turn.injection_flagged))

    # ------------------------------------------------------------ reading

    def summary(self, days: int = 7) -> dict:
        """The last `days` days (UTC), today included, in total and per day."""
        first = (self.now().date() - timedelta(days=days - 1)).isoformat()
        calls = self._rows("SELECT * FROM calls WHERE at >= ?", (first,))
        turns = self._rows("SELECT * FROM turns WHERE at >= ?", (first,))
        by_day: dict[str, tuple[list, list]] = defaultdict(lambda: ([], []))
        for i, rows in enumerate((calls, turns)):
            for r in rows:
                by_day[r["at"][:10]][i].append(r)
        return {"days": days, **self._stats(calls, turns),
                "refusals": dict(Counter(x for t in turns for x in t["refused"].split(",") if x).most_common()),
                "errors": dict(Counter(c["outcome"] for c in calls if c["outcome"] != "ok").most_common()),
                "per_day": [{"day": d, **self._stats(*by_day[d])} for d in sorted(by_day, reverse=True)]}

    @staticmethod
    def _stats(calls: list, turns: list) -> dict:
        conversations = len({t["conversation_id"] for t in turns})
        cost = sum(c["cost_usd"] for c in calls)
        tokens = sum(c["input_tokens"] for c in calls)
        ok = [c["seconds"] for c in calls if c["outcome"] == "ok"]
        return {"conversations": conversations, "messages": len(turns), "model_calls": len(calls),
                "failed_calls": sum(c["outcome"] != "ok" for c in calls),
                "cost_usd": cost, "cost_per_conversation": cost / conversations if conversations else None,
                "call_p50_seconds": percentile(ok, 0.50), "call_p95_seconds": percentile(ok, 0.95),
                "message_p95_seconds": percentile([t["seconds"] for t in turns], 0.95),
                "cached_share": sum(c["cached_tokens"] for c in calls) / tokens if tokens else None,
                "replies_sent_back": sum(t["sent_back"] for t in turns), "flagged": sum(t["flagged"] for t in turns)}

    def prometheus(self) -> str:
        """All-time totals in Prometheus's text format."""
        calls, turns = self._rows("SELECT * FROM calls"), self._rows("SELECT * FROM turns")
        out: list[str] = []

        def metric(name: str, kind: str, about: str, samples: list[tuple[str, float]]) -> None:
            out.extend([f"# HELP policybound_{name} {about}", f"# TYPE policybound_{name} {kind}"])
            out.extend(f"policybound_{name}{labels} {value:g}" if isinstance(value, int) else
                       f"policybound_{name}{labels} {value!r}" for labels, value in samples)

        outcomes = Counter((c["model"], c["outcome"]) for c in calls)
        metric("model_calls_total", "counter", "Model calls by outcome.",
               [(f'{{model="{m}",outcome="{o}"}}', n) for (m, o), n in sorted(outcomes.items())])
        metric("model_cost_usd_total", "counter", "Model cost reported by the gateway.",
               [("", float(sum(c["cost_usd"] for c in calls)))])
        metric("model_tokens_total", "counter", "Tokens; cached ones are part of input.",
               [(f'{{kind="{k}"}}', sum(c[f"{k}_tokens"] for c in calls)) for k in ("input", "cached", "output")])
        seconds = [c["seconds"] for c in calls if c["outcome"] == "ok"]
        name = "policybound_model_call_seconds"
        out.extend([f"# HELP {name} Time of successful model calls.", f"# TYPE {name} histogram",
                    *(f'{name}_bucket{{le="{b}"}} {sum(s <= b for s in seconds)}' for b in BUCKETS),
                    f'{name}_bucket{{le="+Inf"}} {len(seconds)}', f"{name}_sum {float(sum(seconds))!r}",
                    f"{name}_count {len(seconds)}"])
        metric("messages_total", "counter", "Customer messages answered.", [("", len(turns))])
        metric("replies_sent_back_total", "counter", "Drafts the reply check sent back.",
               [("", sum(t["sent_back"] for t in turns))])
        refusals = Counter(x for t in turns for x in t["refused"].split(",") if x)
        metric("tool_refusals_total", "counter", "Tool calls the policy refused, by rule.",
               [(f'{{rule="{r}"}}', n) for r, n in sorted(refusals.items())])
        return "\n".join(out) + "\n"


class ObservedLLM:
    """An LLM that records each call, failed ones included."""

    def __init__(self, llm: LLM, metrics: Metrics):
        self.llm = llm
        self.metrics = metrics
        self.model = llm.model
        self.conversation_id: str | None = None

    def _observed(self, method: str, *args, **kwargs) -> tuple[dict, Usage]:
        start = time.monotonic()
        try:
            answer, usage = getattr(self.llm, method)(*args, **kwargs)
        except Exception as e:
            self.metrics.call(self.model, type(e).__name__, time.monotonic() - start, Usage(), self.conversation_id)
            raise
        self.metrics.call(self.model, "ok", time.monotonic() - start, usage, self.conversation_id)
        return answer, usage

    def chat(self, *args, **kwargs) -> tuple[dict, Usage]:
        return self._observed("chat", *args, **kwargs)

    def json(self, *args, **kwargs) -> tuple[dict, Usage]:
        return self._observed("json", *args, **kwargs)
