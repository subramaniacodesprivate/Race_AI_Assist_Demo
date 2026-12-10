"""tool2can-MCP: Model Context Protocol server on the CCU that owns the CAN bus.

Exposes the voice assistant's vehicle tools (specs/llm/tools.json, target "ccu") plus
``get_vehicle_state`` for status displays. Clients: the v2c-pipeline (which relays tool calls
from the cloud gateway over WebRTC) and, in the future, an on-board/offline assistant.

Transport: MCP Streamable HTTP on 127.0.0.1:8765/mcp (loopback only, no auth needed on the host).

    python -m vdvc_ccu.mcp_server
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Literal

from mcp.server.mcpserver import MCPServer
from pydantic import BaseModel, Field

from .canbus import make_bus
from .tool2can import Tool2Can

log = logging.getLogger("tool2can-mcp")

FunctionId = Literal["balance", "brake_balance", "steering_response", "traction_control", "esp_stabilization"]


class Change(BaseModel):
    function: FunctionId
    mode: Literal["set", "increase", "decrease"]
    value: int = Field(ge=0, le=10, description="Absolute level for 'set', number of steps for increase/decrease")


def build_server(t2c: Tool2Can) -> MCPServer:
    srv = MCPServer(
        "tool2can",
        instructions="Vehicle dynamics tools of the VDVC demonstrator. Every tool result has a 'status' and a short 'message'. Only 'applied' means the ECU confirmed the change.",
        version="2.0.0",
    )

    async def run(name: str, args: dict) -> dict:
        return await asyncio.to_thread(t2c.call, name, args)

    @srv.tool(description="Change one or more vehicle dynamics settings (levels 0-10). 'set' = absolute level, 'increase'/'decrease' = relative steps.")
    async def adjust_vehicle_dynamics(changes: list[Change]) -> dict:
        return await run("adjust_vehicle_dynamics", {"changes": [c.model_dump() for c in changes]})

    @srv.tool(description="Apply a named setup that changes several settings at once.")
    async def apply_preset(preset: Literal["dry_track", "wet_track", "street"]) -> dict:
        return await run("apply_preset", {"preset": preset})

    @srv.tool(description="The driver confirmed the stability-reducing change that is waiting for confirmation.")
    async def confirm_pending_action() -> dict:
        return await run("confirm_pending_action", {})

    @srv.tool(description="Undo the last applied change.")
    async def cancel_last_command() -> dict:
        return await run("cancel_last_command", {})

    @srv.tool(description="Read the levels the ECU currently applies. Changes nothing.")
    async def get_current_settings() -> dict:
        return await run("get_current_settings", {})

    @srv.tool(description="Vehicle state for displays: applied levels, ESP state, speed, CAN health, pending confirmation.")
    async def get_vehicle_state() -> dict:
        return await asyncio.to_thread(t2c.vehicle_state)

    return srv


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    ccu_id = os.environ.get("VDVC_CCU_ID") or os.environ.get("VDVC_THING_NAME", "ccu-sim-01")
    t2c = Tool2Can(make_bus(), ccu_id)
    t2c.start()
    if not t2c.wait_ready(10):
        log.warning("no VDVC_Status from the ESP yet; tools answer 'error' until it appears")
    srv = build_server(t2c)
    host = os.environ.get("MCP_HOST", "127.0.0.1")
    port = int(os.environ.get("MCP_PORT", "8765"))
    log.info("tool2can-MCP for %s on http://%s:%d/mcp", ccu_id, host, port)
    try:
        asyncio.run(srv.run_streamable_http_async(host=host, port=port, stateless_http=True, json_response=True))
    finally:
        t2c.stop()


if __name__ == "__main__":
    main()
