"""Web API and pages: the customer chat at /, and the staff page at /admin (approval queue, escalations, audit log).

The server listens on 127.0.0.1 unless told otherwise. The staff API needs `Authorization: Bearer <key>` when
POLICYBOUND_ADMIN_KEY is set (compared in constant time). Conversations live in memory, with their transcripts
saved to the database for the staff page.
"""

from __future__ import annotations

import hmac
import os
import threading
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .agent import Agent, build_agent
from .business import Business, load_business
from .guardrails import mask
from .providers import LLM, FastRouterLLM, ModelError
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


def create_app(store: Store, llm_factory: Callable[[], LLM] | None = None, admin_key: str | None = None,
               cache: bool = True, business: Business | None = None) -> FastAPI:
    business = business or load_business(store.business())
    app = FastAPI(title=f"policybound: {business.policy.name}", docs_url=None, redoc_url=None)
    agents: OrderedDict[str, tuple[Agent, threading.Lock]] = OrderedDict()
    agents_lock = threading.Lock()
    admin_key = admin_key if admin_key is not None else os.environ.get("POLICYBOUND_ADMIN_KEY")
    make_llm = llm_factory or FastRouterLLM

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
                "help_pages": business.help.pages}

    @app.get("/api/demo-accounts")
    def demo_accounts() -> list[dict]:
        return [{"contact": a["contact"], "order_id": a["order"], "what": a["what"]} for a in business.demo_accounts]

    @app.get("/api/policy")
    def get_policy() -> dict:
        return {"markdown": business.policy.render()}

    @app.post("/api/chat")
    def chat(body: ChatIn) -> dict:
        with agents_lock:
            entry = agents.get(body.conversation_id) if body.conversation_id else None
            if entry is None:
                try:
                    agent = build_agent(store, make_llm(), mode=body.mode, cache=cache, business=business)
                except ModelError as e:
                    raise HTTPException(503, str(e)) from e
                entry = (agent, threading.Lock())
                agents[agent.conversation_id] = entry
                while len(agents) > MAX_CONVERSATIONS:
                    agents.popitem(last=False)
        agent, lock = entry
        with lock:
            if sum(m["role"] == "customer" for m in agent.transcript) >= MAX_MESSAGES:
                raise HTTPException(429, "this chat is too long; start a new one")
            try:
                turn = agent.send(body.message)
            except ModelError as e:
                raise HTTPException(502, str(e)) from e
        customer = store.customer(agent.session.customer_id) if agent.session.customer_id else None
        return {"conversation_id": agent.conversation_id, "mode": agent.tools.mode, "reply": turn.reply,
                "events": [e.to_dict() for e in turn.events], "reply_check": turn.reply_problems,
                "injection_flagged": turn.injection_flagged,
                "verified_as": customer["name"] if customer else None,
                "usage": turn.usage.to_dict(), "conversation_usage": agent.usage.to_dict()}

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

    return app
