"""MCP server: one shop's support tools for Claude Desktop, Claude Code or any MCP client.

    policybound --business kitebird mcp        # speaks MCP over stdio

Add it to Claude Code with:
    claude mcp add kitebird -- uv --directory /path/to/policybound run policybound -b kitebird mcp

The tools are the ones the chat agent has, with the definitions built from the shop's policy file, and every call
goes through the same gateway (tools.Tools.call). So whatever model is on the other end, the identity, policy and
money checks, the approval queue and the audit log apply. No API key is needed: the client brings the model.

Two things differ from the chat agent:
- The client writes the reply to the customer, so the reply check (guardrails.ungrounded) can't run here.
- One server process is one customer chat. Who is verified, and the lock after too many failed attempts, last until
  the process ends. There is deliberately no tool to reset them, because the model could call it. A client that keeps
  one process for several chats must restart the server between customers.

Approving a refund is not a tool either: that stays with a person (`policybound approve`, or the staff page).
"""

from __future__ import annotations

import json
import uuid
from importlib.metadata import version

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from .agent import system_prompt
from .business import Business
from .store import Store
from .tools import Session, Tools

READ_ONLY = {"list_orders", "lookup_order", "check_return_eligibility", "search_help"}


def build_server(store: Store, business: Business | None = None, session: Session | None = None) -> Server:
    """A server for one customer chat. The low-level Server is used because the tool definitions already exist as
    data, built from the policy file."""
    tools = Tools(store, session or Session(f"mcp-{uuid.uuid4().hex[:10]}"), actor="mcp", business=business)
    listed = [types.Tool(name=f["name"], description=f["description"], input_schema=f["parameters"],
                         annotations=types.ToolAnnotations(read_only_hint=f["name"] in READ_ONLY))
              for f in (s["function"] for s in tools.schemas)]

    async def list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=listed)

    async def call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        result = tools.call(params.name, params.arguments)
        # a policy refusal is an answer the model should pass on; only a malformed call is an error
        return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(result,
                                                                                            ensure_ascii=False))],
                                    structured_content=result, is_error="error" in result)

    return Server(f"policybound-{tools.business.name}", version=version("policybound"),
                  instructions=system_prompt("guarded", store, tools.policy),
                  on_list_tools=list_tools, on_call_tool=call_tool)


def run(store: Store, business: Business) -> None:
    server = build_server(store, business)

    async def serve() -> None:
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    anyio.run(serve)
