"""The same agent as a LangGraph graph.

    START -> receive -> model -> tools -> model ...
                          |
                          +----> check -> model   (once, if the draft states something nothing supports)
                                   |
                                   +----> END

The loop in agent.py and this graph share the prompt, the tools gateway and the reply check, so there is one set of
rules and the two can be compared fairly: only the control flow differs. What LangGraph adds is an explicit graph that
can be drawn (`GraphAgent.diagram()`) and the conversation held by a checkpointer, saved after every step and keyed by
thread id. What it doesn't change: the policy holds because of tools.Tools, not because of the framework.

The checkpointer holds messages only. Who the customer has proved to be lives in tools.Session, never in the graph's
state, so nothing the model writes can change it.

Needs the `langgraph` extra: uv sync --extra langgraph
"""

from __future__ import annotations

from typing import Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from .agent import FALLBACK, STEP_LIMIT, Agent, Turn


class State(TypedDict, total=False):
    messages: list[dict[str, Any]]
    text: str  # the customer's new message
    steps: int  # model calls so far this turn
    draft_at: int | None  # where the rejected draft and the note about it sit in messages
    reply: str | None


class GraphAgent(Agent):
    def __init__(self, *args: Any, checkpointer: Any = None, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._turn = Turn(reply="")
        g = StateGraph(State)
        g.add_node("receive", self._receive)
        g.add_node("model", self._model)
        g.add_node("tools", self._tools)
        g.add_node("check", self._check)
        g.add_edge(START, "receive")
        g.add_edge("receive", "model")
        g.add_conditional_edges("model", lambda s: "tools" if s["messages"][-1].get("tool_calls") else "check",
                                ["tools", "check"])
        g.add_conditional_edges("tools", self._next, ["model", END])
        g.add_conditional_edges("check", self._next, ["model", END])
        self.graph = g.compile(checkpointer=checkpointer or InMemorySaver())

    @property
    def config(self) -> dict:
        # receive, then every model call is followed by one tools or check step
        return {"configurable": {"thread_id": self.conversation_id}, "recursion_limit": 2 * self.max_steps + 2}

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
        else:
            self._turn.reply = state["reply"]
        return self._finish(self._turn)

    # ------------------------------------------------------------------ nodes

    def _receive(self, state: State) -> State:
        messages = state.get("messages") or [{"role": "system", "content": self.system}]
        return {"messages": [*messages, {"role": "user", "content": state["text"]}], "steps": 0, "draft_at": None,
                "reply": None}

    def _model(self, state: State) -> State:
        message, usage = self.llm.chat(state["messages"], tools=self.tools.schemas, cache=self.cache)
        self._turn.usage += usage
        return {"messages": [*state["messages"], message], "steps": state["steps"] + 1}

    def _tools(self, state: State) -> State:
        return {"messages": [*state["messages"], *self._run_tools(state["messages"][-1], self._turn)]}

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

    def _next(self, state: State) -> str:
        return END if state["reply"] is not None or state["steps"] >= self.max_steps else "model"

    @staticmethod
    def _without_draft(state: State) -> list[dict]:
        """The conversation keeps the reply that was sent, not the draft or the note about it."""
        at, messages = state["draft_at"], state["messages"]
        return messages if at is None else messages[:at] + messages[at + 2:]
