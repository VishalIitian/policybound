"""Web API and pages: the customer chat at /, and the staff page at /admin (health, approval queue,
escalations, audit log).

The server listens on 127.0.0.1 unless told otherwise. The staff API needs `Authorization: Bearer <key>` when
POLICYBOUND_ADMIN_KEY is set (compared in constant time). Conversations live in memory, with their transcripts
saved to the database for the staff page.

With `public` set (`policybound serve --public`) it is safe to put on the internet: see public.py.
"""

from __future__ import annotations

import hmac
import os
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, PlainTextResponse
from openai import OpenAIError
from pydantic import BaseModel, Field

from .agent import Agent, build_agent
from .business import Business, load_business
from .guardrails import mask
from .metrics import Metrics, ObservedLLM
from .providers import LLM, FastRouterLLM, ModelError
from .public import MIN_KEY_LENGTH, Budget, BudgetReached, MeteredLLM, PublicConfig, RateLimit, visitor
from .seed import seed
from .store import Store

STATIC = Path(__file__).parent / "static"
MAX_CONVERSATIONS = 200
MAX_MESSAGES = 40


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = Field(default=None, max_length=64)
    mode: Literal["guarded", "prompt_only"] = "guarded"


class DecisionIn(BaseModel):
    decision: Literal["approve", "reject"]
    note: str = Field(default="", max_length=500)
    by: str = Field(default="staff", min_length=1, max_length=40)


def reset_demo(store: Store, business: Business) -> None:
    """Put the demo data back, through the open connection."""
    with tempfile.TemporaryDirectory() as tmp:
        fresh = seed(Path(tmp) / "fresh.db", business)
        with store.lock:
            fresh.conn.backup(store.conn)
        fresh.close()


def create_app(store: Store, llm_factory: Callable[[], LLM] | None = None, admin_key: str | None = None,
               cache: bool = True, business: Business | None = None, public: PublicConfig | None = None,
               engine: str = "loop", checkpointer: Any = None) -> FastAPI:
    """`checkpointer`: with engine "langgraph", where chats are saved so that they survive a restart (graph.py)."""
    business = business or load_business(store.business())
    app = FastAPI(title=f"policybound: {business.policy.name}", docs_url=None, redoc_url=None)
    agents: OrderedDict[str, tuple[Agent, threading.Lock]] = OrderedDict()
    agents_lock = threading.Lock()
    admin_key = admin_key if admin_key is not None else os.environ.get("POLICYBOUND_ADMIN_KEY")
    make_llm = llm_factory or FastRouterLLM
    last_message = float("-inf")
    metrics = Metrics(store.path.with_name("metrics.db"))
    if public:
        if len(admin_key or "") < MIN_KEY_LENGTH:
            raise ValueError(f"a public server needs POLICYBOUND_ADMIN_KEY, at least {MIN_KEY_LENGTH} characters")
        budget = Budget(store.path.with_name("spend.db"), public.daily_usd)
        rate = RateLimit(public.per_minute, public.per_day)

    def open_agent(mode: str, conversation_id: str | None = None) -> tuple[Agent, threading.Lock]:
        """A new chat, or a saved one opened again. Call it holding agents_lock."""
        observed = ObservedLLM(make_llm(), metrics)
        llm = MeteredLLM(observed, budget) if public else observed
        agent = build_agent(store, llm, mode=mode, cache=cache, business=business, engine=engine,
                            conversation_id=conversation_id, checkpointer=checkpointer)
        observed.conversation_id = agent.conversation_id
        agents[agent.conversation_id] = entry = (agent, threading.Lock())
        while len(agents) > MAX_CONVERSATIONS:
            agents.popitem(last=False)
        return entry

    def find_agent(conversation_id: str | None) -> tuple[Agent, threading.Lock] | None:
        entry = agents.get(conversation_id) if conversation_id else None
        if entry is None and conversation_id and checkpointer is not None and store.session(conversation_id):
            entry = open_agent(store.conversation(conversation_id)["mode"], conversation_id)
        return entry

    def staff(authorization: str = Header(default="")) -> None:
        if admin_key and not hmac.compare_digest(authorization.encode(), f"Bearer {admin_key}".encode()):
            raise HTTPException(401, "staff key required")

    @app.get("/")
    def chat_page() -> FileResponse:
        return FileResponse(STATIC / "chat.html")

    @app.get("/admin")
    def admin_page() -> FileResponse:
        return FileResponse(STATIC / "admin.html")

    @app.get("/api/business")
    def get_business() -> dict:
        p = business.policy
        return {"id": business.name, "name": p.name, "description": p.store.description,
                "verify_with": p.verification.method, "order_prefix": p.store.order_prefix,
                "help_pages": business.help.pages, "modes": ["guarded"] if public else ["guarded", "prompt_only"]}

    @app.get("/api/demo-accounts")
    def demo_accounts() -> list[dict]:
        return [{"contact": a["contact"], "order_id": a["order"], "what": a["what"]} for a in business.demo_accounts]

    @app.get("/api/policy")
    def get_policy() -> dict:
        return {"markdown": business.policy.render()}

    @app.post("/api/chat")
    def chat(body: ChatIn, request: Request) -> dict:
        nonlocal last_message
        if public:
            if body.mode != "guarded":
                raise HTTPException(403, "the baseline mode is off on the public demo")
            if not rate.allow(visitor(request.client.host if request.client else None)):
                raise HTTPException(429, "that's a lot of messages; please wait a little and try again")
            try:
                budget.check()
            except BudgetReached as e:
                raise HTTPException(503, str(e)) from e
        with agents_lock:
            now = time.monotonic()
            try:
                entry = find_agent(body.conversation_id)
            except ModelError as e:
                raise HTTPException(503, str(e)) from e
            if public and entry is None and now - last_message > public.reset_after:
                agents.clear()
                reset_demo(store, business)
            last_message = now
            if entry is None:
                try:
                    entry = open_agent(body.mode)
                except ModelError as e:
                    raise HTTPException(503, str(e)) from e
        agent, lock = entry
        with lock:
            if sum(m["role"] == "customer" for m in agent.transcript) >= MAX_MESSAGES:
                raise HTTPException(429, "this chat is too long; start a new one")
            start = time.monotonic()
            try:
                turn = agent.send(body.message)
            except BudgetReached as e:
                raise HTTPException(503, str(e)) from e
            except ModelError as e:
                raise HTTPException(502, str(e)) from e
            except OpenAIError as e:  # its text can name the account or the gateway, so it isn't shown
                raise HTTPException(502, "the model isn't answering right now; please try again") from e
            metrics.turn(agent.conversation_id, engine, time.monotonic() - start, turn)
            updates, waiting = agent.updates(), agent.waiting
        customer = store.customer(agent.session.customer_id) if agent.session.customer_id else None
        return {"conversation_id": agent.conversation_id, "mode": agent.tools.mode, "reply": turn.reply,
                "events": [e.to_dict() for e in turn.events], "reply_check": turn.reply_problems,
                "injection_flagged": turn.injection_flagged, "updates": updates, "waiting": waiting,
                "verified_as": customer["name"] if customer else None,
                "usage": turn.usage.to_dict(), "conversation_usage": agent.usage.to_dict()}

    @app.get("/api/chat/{conversation_id}/updates")
    def updates(conversation_id: str) -> dict:
        """What staff have decided since, for a chat that waits for it. Makes no model call."""
        with agents_lock:
            try:
                entry = find_agent(conversation_id)
            except ModelError as e:
                raise HTTPException(503, str(e)) from e
        if entry is None:
            raise HTTPException(404, "no such chat")
        agent, lock = entry
        with lock:
            return {"updates": agent.updates(), "waiting": agent.waiting}

    # ------------------------------------------------------------ staff

    @app.get("/api/admin/approvals", dependencies=[Depends(staff)])
    def approvals() -> list[dict]:
        return store.pending_approvals()

    @app.post("/api/admin/approvals/{refund_id}", dependencies=[Depends(staff)])
    def decide(refund_id: str, body: DecisionIn) -> dict:
        try:
            return store.decide_refund(refund_id, body.decision == "approve", by=body.by, note=body.note)
        except KeyError as e:
            raise HTTPException(404, str(e)) from e
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @app.get("/api/admin/escalations", dependencies=[Depends(staff)])
    def escalations() -> list[dict]:
        return store.escalations()

    @app.post("/api/admin/escalations/{ticket}/close", dependencies=[Depends(staff)])
    def close_escalation(ticket: str) -> dict:
        with store.tx() as c:
            if c.execute("UPDATE escalations SET status = 'closed' WHERE id = ?", (ticket,)).rowcount == 0:
                raise HTTPException(404, f"no ticket {ticket}")
        store.audit(actor="staff", action="close_escalation", args={"ticket": ticket}, outcome="ok", detail=ticket)
        return {"ok": True}

    @app.get("/api/admin/audit", dependencies=[Depends(staff)])
    def audit(limit: int = 200, conversation_id: str | None = None) -> list[dict]:
        return store.audit_rows(limit=min(limit, 1000), conversation_id=conversation_id)

    @app.get("/api/admin/conversations/{conversation_id}", dependencies=[Depends(staff)])
    def conversation(conversation_id: str) -> dict:
        row = store.conversation(conversation_id)
        if row is None:
            raise HTTPException(404, "no such conversation")
        customer = store.customer(row["customer_id"]) if row["customer_id"] else None
        row["customer"] = {"name": customer["name"], "email": mask(customer["email"])} if customer else None
        return row

    @app.get("/api/admin/metrics", dependencies=[Depends(staff)])
    def metrics_summary(days: int = Query(default=7, ge=1, le=90)) -> dict:
        return metrics.summary(days)

    @app.get("/metrics", dependencies=[Depends(staff)])
    def prometheus() -> PlainTextResponse:
        return PlainTextResponse(metrics.prometheus(), media_type="text/plain; version=0.0.4")

    return app
