"""Limits for running the demo on the open internet (`policybound serve --public`).

Anyone can open a public demo, and every message costs the owner money, so:

- Budget: a daily cap on model spend. It is checked before every model call, not once per message, because one
  message can lead to ten calls. The total is kept in its own small database, so a restart doesn't reset it.
- RateLimit: messages per visitor per minute and per day.

The server also turns off the baseline mode, requires a staff key, and puts the demo data back after a quiet spell
(server.py).
"""

from __future__ import annotations

import ipaddress
import os
import sqlite3
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .providers import LLM, ModelError, Usage, uncached_cost

MIN_KEY_LENGTH = 20
# charged when the gateway reports no cost and the model's price isn't known: better to stop early than never
UNKNOWN_COST = 0.01


class BudgetReached(ModelError):
    """The day's model budget is spent."""


@dataclass
class PublicConfig:
    daily_usd: float = 0.50
    per_minute: int = 8
    per_day: int = 60
    reset_after: float = 30 * 60  # seconds without a message before the next new chat gets fresh demo data

    @classmethod
    def from_env(cls) -> PublicConfig:
        env = os.environ.get
        config = cls(daily_usd=float(env("POLICYBOUND_DAILY_USD") or cls.daily_usd),
                     per_minute=int(env("POLICYBOUND_PER_MINUTE") or cls.per_minute),
                     per_day=int(env("POLICYBOUND_PER_DAY") or cls.per_day))
        if not 0 < config.daily_usd < float("inf") or config.per_minute < 1 or config.per_day < 1:
            raise ValueError("the public limits must be above zero")
        return config


class Budget:
    """Model spend per UTC day."""

    def __init__(self, path: str | Path, daily_usd: float, today: Callable[[], str] | None = None):
        self.daily_usd = daily_usd
        self.today = today or (lambda: datetime.now(UTC).date().isoformat())
        self.lock = threading.Lock()
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.execute("CREATE TABLE IF NOT EXISTS spend (day TEXT PRIMARY KEY, usd REAL NOT NULL)")

    def spent(self) -> float:
        with self.lock:
            row = self.conn.execute("SELECT usd FROM spend WHERE day = ?", (self.today(),)).fetchone()
        return row[0] if row else 0.0

    def check(self) -> None:
        if self.spent() >= self.daily_usd:
            raise BudgetReached("The demo has used up today's budget. Please come back tomorrow.")

    def add(self, usd: float) -> None:
        with self.lock:
            self.conn.execute("INSERT INTO spend VALUES (?, ?) ON CONFLICT(day) DO UPDATE SET usd = usd + excluded.usd",
                              (self.today(), usd))


class MeteredLLM:
    """An LLM that checks the budget before each call and records the cost after it. Calls already running when the
    cap is reached still finish, so the day can end a few calls (well under a cent each) over it."""

    def __init__(self, llm: LLM, budget: Budget):
        self.llm = llm
        self.budget = budget
        self.model = llm.model

    def _metered(self, method: str, *args, **kwargs) -> tuple[dict, Usage]:
        self.budget.check()
        answer, usage = getattr(self.llm, method)(*args, **kwargs)
        self.budget.add(usage.cost_usd or uncached_cost(self.model, usage) or UNKNOWN_COST)
        return answer, usage

    def chat(self, *args, **kwargs) -> tuple[dict, Usage]:
        return self._metered("chat", *args, **kwargs)

    def json(self, *args, **kwargs) -> tuple[dict, Usage]:
        return self._metered("json", *args, **kwargs)


def visitor(host: str | None) -> str:
    """The address to count by. An IPv6 user usually has a whole /64, so that counts as one visitor."""
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return host or "unknown"
    return str(ipaddress.ip_network((ip, 64), strict=False)) if ip.version == 6 else str(ip)


class RateLimit:
    def __init__(self, per_minute: int, per_day: int, clock: Callable[[], float] = time.monotonic,
                 max_visitors: int = 10_000):
        self.per_minute, self.per_day, self.clock, self.max_visitors = per_minute, per_day, clock, max_visitors
        self.seen: OrderedDict[str, deque[float]] = OrderedDict()
        self.lock = threading.Lock()

    def allow(self, who: str) -> bool:
        now = self.clock()
        with self.lock:
            times = self.seen.setdefault(who, deque())
            self.seen.move_to_end(who)
            while len(self.seen) > self.max_visitors:
                self.seen.popitem(last=False)
            while times and now - times[0] >= 86_400:
                times.popleft()
            if len(times) >= self.per_day or sum(now - t < 60 for t in times) >= self.per_minute:
                return False
            times.append(now)
            return True
