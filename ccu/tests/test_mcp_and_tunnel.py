"""tool2can-MCP server and the v2c tool tunnel, with the MCP client in memory."""

import asyncio
import json

import pytest

from rig import tool2can_rig
from vdvc_ccu import specs
from vdvc_ccu.mcp_server import build_server
from vdvc_ccu.v2c_pipeline import McpTools, ToolTunnel


@pytest.fixture
def rig():
    with tool2can_rig() as r:
        yield r


def test_mcp_tools_match_spec(rig):
    _, t2c = rig
    srv = build_server(t2c)

    async def go():
        from mcp.client.client import Client

        async with Client(srv) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert set(specs.ccu_tool_names()) <= names and "get_vehicle_state" in names
            assert "consult_reasoner" not in names
            res = await c.call_tool("adjust_vehicle_dynamics", {"changes": [{"function": "traction_control", "mode": "set", "value": 6}]})
            body = json.loads(res.content[0].text)
            assert body["status"] == "applied" and body["levels"]["traction_control"] == 6
            bad = await c.call_tool("adjust_vehicle_dynamics", {"changes": [{"function": "wings", "mode": "set", "value": 6}]})
            assert bad.is_error

    asyncio.run(go())


def test_tunnel_tool_call_roundtrip(rig):
    _, t2c = rig
    tunnel = ToolTunnel(McpTools(build_server(t2c)), "ccu-test", specs.ccu_tool_names())
    sent = []

    async def send(obj):
        sent.append(obj)

    async def go():
        call = {"type": "tool_call", "id": "tu-1", "name": "apply_preset", "input": {"preset": "street"}}
        await tunnel.handle(json.dumps(call), send)
        await tunnel.handle(json.dumps({"type": "tool_call", "id": "tu-2", "name": "rm_rf", "input": {}}), send)
        await tunnel.handle(json.dumps({"type": "ping", "ts_ms": 1}), send)
        await tunnel.handle("not json", send)
        await tunnel.tools.close()

    asyncio.run(go())
    results = [m for m in sent if m["type"] == "tool_result"]
    assert results[0]["id"] == "tu-1" and results[0]["result"]["status"] in ("applied", "no_change")
    assert results[1]["result"]["status"] == "error"
    assert any(m["type"] == "state" and m["state"]["can_ok"] for m in sent)
    assert {"type": "pong", "ts_ms": 1} in sent
    assert tunnel.hello()["tools"] == specs.ccu_tool_names()
