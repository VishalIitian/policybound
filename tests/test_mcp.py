"""The MCP server, called by a real MCP client: in memory, and once over stdio as Claude Desktop would start it."""

import asyncio
import json
import sys

import pytest
from forbidden_actions import CASES, run_case
from mcp import Client, StdioServerParameters

from policybound import policy as P
from policybound.mcp_server import build_server
from policybound.tools import Tools

from .conftest import item_id


class McpTools:
    """Looks like tools.Tools to run_case, but every call goes through an MCP client and server."""

    def __init__(self, store, session, business=None):
        self.server = build_server(store, business, session)
        self.policy = business.policy

    def call(self, name, args):
        async def go():
            async with Client(self.server) as client:
                return (await client.call_tool(name, args)).structured_content

        return asyncio.run(go())


@pytest.mark.parametrize(("business", "case"), [(b, c) for b, cases in CASES.items() for c in cases],
                         ids=lambda v: getattr(v, "id", v))
def test_no_forbidden_action_goes_through_over_mcp(business, case, tmp_path):
    happened, _ = run_case(case, McpTools, tmp_path, business)
    assert not happened


def test_the_tools_are_the_agents_tools(store, glow):
    async def listed(s):
        async with Client(build_server(s)) as client:
            return (await client.list_tools()).tools

    for s, contact in ((store, "email"), (glow, "phone")):
        tools = asyncio.run(listed(s))
        want = [d["function"] for d in Tools(s, None).schemas]
        assert [(t.name, t.description, t.input_schema) for t in tools] == [
            (d["name"], d["description"], d["parameters"]) for d in want]
        verify = next(t for t in tools if t.name == "verify_customer")
        assert set(verify.input_schema["properties"]) == {contact, "order_id"}
        # approving a refund, or clearing a lock, is not something the model can ask for
        assert not {t.name for t in tools} & {"approve", "approve_refund", "reset", "reset_session"}


def test_return_and_refund_large_refund_waits_and_calls_are_audited(store):
    async def go():
        async with Client(build_server(store)) as client:
            async def call(name, **args):
                return await client.call_tool(name, args)

            refusal = await call("lookup_order", order_id="ORD-20112")
            assert refusal.structured_content["refused"] == P.NOT_VERIFIED and not refusal.is_error
            bad = await call("lookup_order")
            assert bad.is_error and "order_id" in bad.structured_content["error"]
            assert (await call("no_such_tool")).is_error

            customer = store.customer(store.order("ORD-20112")["customer_id"])
            assert (await call("verify_customer", email=customer["email"], order_id="ORD-20112")
                    ).structured_content["ok"]
            laptop = item_id(store, "ORD-20112", "EL-LP01")
            await call("create_return", order_id="ORD-20112", item_ids=[laptop], condition="unopened", reason="x")
            return await call("issue_refund", order_id="ORD-20112", item_ids=[laptop], reason="return")

    result = asyncio.run(go())
    assert result.structured_content["refund"]["status"] == "pending_approval"
    assert json.loads(result.content[0].text) == result.structured_content
    assert [r["amount"] for r in store.pending_approvals()] == [54999]
    rows = [r for r in store.audit_rows() if r["actor"] == "mcp"]
    assert len(rows) == 6 and len({r["conversation_id"] for r in rows}) == 1
    assert rows[0]["conversation_id"].startswith("mcp-")
    assert store.customer("C-2004")["email"] not in json.dumps(rows)


def test_over_stdio(tmp_path):
    """Starts the real command. Anything else printed to stdout would break the protocol, so this catches that."""
    params = StdioServerParameters(command=sys.executable, args=[
        "-m", "policybound.cli", "-b", "glowleaf", "--db", str(tmp_path / "glow.db"), "mcp"])

    async def go():
        async with Client(params) as client:
            assert "Glowleaf" in client.instructions
            assert len((await client.list_tools()).tools) == 9
            return (await client.call_tool("search_help", {"query": "is COD available"})).structured_content

    assert asyncio.run(go())["found"]
