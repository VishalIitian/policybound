"""The same agent as a LangGraph graph.

    START -> receive -> model -> tools -> model ...
                          |
                          +----> check -> model   (once, if the draft states something nothing supports)
                                   |
                                   +----> END, or wait (a refund needs a person) -> END

A refund above the shop's limit waits for a member of staff, maybe for days. The graph pauses there: `wait` calls
LangGraph's interrupt(), and with a checkpointer on disk (`saved_chats`) the paused chat survives a restart. The
customer can keep chatting meanwhile. When staff have decided, `updates()` resumes the graph, which tells the customer.
What it says is read from the store, not from whatever resumed the graph and not from the model, so neither can
announce a refund that nobody approved.

The loop in agent.py and this graph share the prompt, the tools gateway and the reply check, so there is one set of
rules and the two can be compared fairly: only the control flow differs. What LangGraph adds is an explicit graph that
can be drawn (`GraphAgent.diagram()`) and the conversation held by a checkpointer, saved after every step and keyed by
thread id. What it doesn't change: the policy holds because of tools.Tools, not because of the framework.

The checkpointer holds the messages and which refunds are waiting. Who the customer has proved to be lives in
tools.Session, never in the graph's state, so nothing the model writes can change it. For saved chats the session is
kept in the store.

Needs the `langgraph` extra: uv sync --extra langgraph
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from . import policy as P
from .agent import FALLBACK, STEP_LIMIT, Agent, Turn

UPDATE = "An update on your refund"


class State(TypedDict, total=False):
    messages: list[dict[str, Any]]
    text: str  # the customer's new message
    steps: int  # model calls so far this turn
    draft_at: int | None  # where the rejected draft and the note about it sit in messages
    reply: str | None
    waiting: list[str]  # refunds that staff have yet to decide


def saved_chats(path: Path) -> Any:
    """A checkpointer that keeps paused chats in a SQLite file, so they outlive the server."""
    from langgraph.checkpoint.sqlite import SqliteSaver

    return SqliteSaver(sqlite3.connect(path, check_same_thread=False))


class GraphAgent(Agent):
    def __init__(self, *args: Any, checkpointer: Any = None, **kwargs: Any):
        """With a `checkpointer`, the chat can be carried on by another GraphAgent with the same conversation id."""
        super().__init__(*args, **kwargs)
        self.saved = checkpointer is not None
        self._turn = Turn(reply="")
        g = StateGraph(State)
        g.add_node("receive", self._receive)
        g.add_node("model", self._model)
        g.add_node("tools", self._tools)
        g.add_node("check", self._check)
        g.add_node("wait", self._wait)
        g.add_edge(START, "receive")
        g.add_edge("receive", "model")
        g.add_conditional_edges("model", lambda s: "tools" if s["messages"][-1].get("tool_calls") else "check",
                                ["tools", "check"])
        g.add_conditional_edges("tools", self._next, ["model", "wait", END])
        g.add_conditional_edges("check", self._next, ["model", "wait", END])
        g.add_conditional_edges("wait", self._done, ["wait", END])
        self.graph = g.compile(checkpointer=checkpointer if self.saved else InMemorySaver())
        self.messages = self._state().get("messages") or self.messages

    @property
    def config(self) -> dict:
        # receive, then every model call is followed by one tools or check step, then the wait
        return {"configurable": {"thread_id": self.conversation_id}, "recursion_limit": 2 * self.max_steps + 3}

    def _state(self) -> dict:
        return self.graph.get_state(self.config).values

    @property
    def waiting(self) -> list[str]:
        return self._state().get("waiting") or []

    def diagram(self) -> str:
        """The graph as Mermaid."""
        return self.graph.get_graph().draw_mermaid()

    def send(self, text: str) -> Turn:
        self._turn = self._start(text)
        state = self.graph.invoke({"text": text}, self.config)
        self.messages = state["messages"]
        if state["reply"] is None:
            self._turn.reply, self._turn.unresolved = FALLBACK, [STEP_LIMIT]
            self.messages = self._without_draft(state) + [{"role": "assistant", "content": FALLBACK}]
            self.graph.update_state(self.config, {"messages": self.messages, "draft_at": None}, as_node="check")
            if self.waiting:
                self.graph.invoke(None, self.config)  # that rewrote the state, so pause again
        else:
            self._turn.reply = state["reply"]
        return self._finish(self._turn)

    def updates(self) -> list[str]:
        """Resume the paused graph if staff have decided on a refund. Returns every update given in this chat."""
        if any(self._refund(r)["status"] != "pending_approval" for r in self.waiting):
            self.messages = self.graph.invoke(Command(resume=True), self.config)["messages"]
            self._save()
        return super().updates()

    def _save(self) -> None:
        super()._save()
        if self.saved:
            self.store.save_session(self.session)

    # ------------------------------------------------------------------ nodes

    def _receive(self, state: State) -> State:
        messages = state.get("messages") or [{"role": "system", "content": self.system}]
        news, waiting = self._decided(state.get("waiting") or [])  # staff may have decided since the last message
        return {"messages": [*messages, *news, {"role": "user", "content": state["text"]}], "steps": 0,
                "draft_at": None, "reply": None, "waiting": waiting}

    def _model(self, state: State) -> State:
        message, usage = self.llm.chat(state["messages"], tools=self.tools.schemas, cache=self.cache)
        self._turn.usage += usage
        return {"messages": [*state["messages"], message], "steps": state["steps"] + 1}

    def _tools(self, state: State) -> State:
        first = len(self._turn.events)
        messages = self._run_tools(state["messages"][-1], self._turn)
        refunds = [e.result.get("refund") or {} for e in self._turn.events[first:]]
        pending = [r["refund_id"] for r in refunds if r.get("status") == "pending_approval"]
        return {"messages": [*state["messages"], *messages], "waiting": [*state["waiting"], *pending]}

    def _check(self, state: State) -> State:
        reply = (state["messages"][-1].get("content") or "").strip()
        before = state["messages"][:-1]
        problems = self._problems(reply)
        if problems and state["draft_at"] is None:
            self._turn.reply_problems = problems
            return {"messages": [*before, *self._retry_note(reply, problems)], "draft_at": len(before)}
        self._turn.unresolved = problems if state["draft_at"] is not None else []
        reply = reply or FALLBACK
        kept = self._without_draft({**state, "messages": before})
        return {"messages": [*kept, {"role": "assistant", "content": reply}], "draft_at": None, "reply": reply}

    def _wait(self, state: State) -> State:
        interrupt({"refunds waiting for staff": state["waiting"]})
        news, waiting = self._decided(state["waiting"])
        return {"messages": [*state["messages"], *news], "waiting": waiting}

    def _next(self, state: State) -> str:
        return self._done(state) if state["reply"] is not None or state["steps"] >= self.max_steps else "model"

    @staticmethod
    def _done(state: State) -> str:
        return "wait" if state["waiting"] else END

    # ------------------------------------------------------------------ staff decisions

    def _refund(self, refund_id: str) -> dict:
        return self.store.one("SELECT r.*, o.payment_method FROM refunds r JOIN orders o ON o.id = r.order_id "
                              "WHERE r.id = ?", (refund_id,))

    def _decided(self, waiting: list[str]) -> tuple[list[dict], list[str]]:
        """What to tell the customer about refunds that staff have decided, and the refunds still waiting."""
        news, still = [], []
        for refund_id in waiting:
            r = self._refund(refund_id)
            if r["status"] == "pending_approval":
                still.append(refund_id)
                continue
            what = f"{UPDATE} {refund_id} of {P.money(r['amount'])} for order {r['order_id']}"
            if r["status"] == "rejected":
                text = (f"{what}: a member of staff has looked at it and did not approve it. If you would like "
                        "someone to go over it with you, tell me here and I'll pass that on.")
            else:
                by_hand = self.policy.pay_on_delivery(r["payment_method"])
                text = (f"{what}: a member of staff has approved it. The money goes back "
                        + ("by bank transfer, which staff arrange." if by_hand
                           else f"the way you paid ({r['payment_method']})."))
            # Look the order up for real before saying so. Without a tool result behind it, the model later took the
            # update back as something it had made up; a customer can paste the same words, but not a tool result.
            args = json.dumps({"order_id": r["order_id"]})
            look_up = {"role": "assistant", "content": None, "tool_calls": [
                {"id": f"update-{refund_id}", "type": "function", "function": {"name": "lookup_order",
                                                                               "arguments": args}}]}
            news += [look_up, *self._run_tools(look_up, Turn(reply="")), {"role": "assistant", "content": text}]
            # the reply check goes by the latest status it has seen
            self.session.facts.append(json.dumps({"refund": {
                "refund_id": refund_id, "amount": r["amount"], "status": r["status"]}}))
            self.transcript.append({"role": "agent", "text": text, "update": refund_id})
        return news, still

    @staticmethod
    def _without_draft(state: State) -> list[dict]:
        """The conversation keeps the reply that was sent, not the draft or the note about it."""
        at, messages = state["draft_at"], state["messages"]
        return messages if at is None else messages[:at] + messages[at + 2:]
