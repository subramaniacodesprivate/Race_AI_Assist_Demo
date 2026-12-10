"""v2c-pipeline: connects the CCU to the cloud gateway and relays tool calls to tool2can-MCP.

    cloud gateway (KVS WebRTC MASTER, channel vdvc-vehicle)
        <- WebRTC data channel "vdvc" (DTLS/SCTP, via KVS TURN if needed) ->
    v2c-pipeline (VIEWER, clientId = CCU id)
        -> MCP Streamable HTTP (127.0.0.1:8765/mcp) -> tool2can-MCP -> CAN

In the counterpart's car the same pipeline also carries the microphone audio (Jabra via ALSA,
optional wake word); here the Android app carries the audio on its own channel (vdvc-voice), so
this pipeline only handles the tool tunnel and the vehicle state. See specs/webrtc/README.md.

    python -m vdvc_ccu.v2c_pipeline
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import random
import time
from typing import Any, Awaitable, Callable

log = logging.getLogger("v2c-pipeline")

VERSION = "2.0.0"
MAX_MESSAGE = 16 * 1024


class McpTools:
    """Thin MCP client for tool2can with lazy (re)connect."""

    def __init__(self, server: Any):
        self._server = server  # URL string, or an MCPServer instance in tests
        self._client = None
        self._stack: contextlib.AsyncExitStack | None = None
        self._lock = asyncio.Lock()

    async def _ensure(self):
        if self._client is None:
            from mcp.client.client import Client

            self._stack = contextlib.AsyncExitStack()
            self._client = await self._stack.enter_async_context(Client(self._server, read_timeout_seconds=10))
        return self._client

    async def close(self) -> None:
        if self._stack is not None:
            with contextlib.suppress(Exception):
                await self._stack.aclose()
        self._client, self._stack = None, None

    async def call(self, name: str, args: dict) -> dict:
        async with self._lock:
            for attempt in (1, 2):
                try:
                    client = await self._ensure()
                    res = await client.call_tool(name, args)
                    text = "".join(getattr(c, "text", "") for c in res.content)
                    if res.is_error:
                        return {"status": "error", "message": text[:500] or "tool error"}
                    try:
                        out = json.loads(text) if text else {}
                    except ValueError:
                        out = {"status": "ok", "message": text}
                    return out if isinstance(out, dict) else {"status": "ok", "result": out}
                except Exception as exc:  # noqa: BLE001 - reconnect once, then report
                    log.warning("MCP call %s failed (attempt %d): %s", name, attempt, exc)
                    await self.close()
            return {"status": "error", "message": "tool2can-MCP on the CCU is not reachable"}


class ToolTunnel:
    """Transport-independent message handling (unit-tested without WebRTC)."""

    def __init__(self, tools: McpTools, ccu_id: str, tool_names: list[str]):
        self.tools = tools
        self.ccu_id = ccu_id
        self.tool_names = tool_names
        self.last_rx = time.monotonic()

    def hello(self) -> dict:
        return {"type": "hello", "role": "ccu", "ccu_id": self.ccu_id, "tools": self.tool_names, "version": VERSION}

    async def state(self) -> dict:
        st = await self.tools.call("get_vehicle_state", {})
        return {"type": "state", "state": st}

    async def handle(self, raw: str | bytes, send: Callable[[dict], Awaitable[None]]) -> None:
        self.last_rx = time.monotonic()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        if len(raw) > MAX_MESSAGE:
            log.warning("dropping oversized message (%d bytes)", len(raw))
            return
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        mtype = msg.get("type")
        if mtype == "ping":
            await send({"type": "pong", "ts_ms": msg.get("ts_ms")})
        elif mtype == "tool_call":
            call_id, name = str(msg.get("id", "")), str(msg.get("name", ""))
            args = msg.get("input") if isinstance(msg.get("input"), dict) else {}
            if name not in self.tool_names:
                result = {"status": "error", "message": f"Tool {name!r} is not available on the vehicle."}
            else:
                result = await self.tools.call(name, args)
            await send({"type": "tool_result", "id": call_id, "result": result})
            await send(await self.state())  # displays update right away


async def run_peer(signaling, tunnel: ToolTunnel, *, state_interval: float = 1.0, idle_timeout: float = 20.0) -> None:
    """One WebRTC session as VIEWER. Returns when the connection is lost."""
    from aiortc import RTCPeerConnection, RTCSessionDescription

    from .kvs_signaling import rtc_configuration, to_aiortc_candidate

    await signaling.connect()
    ice = await asyncio.to_thread(signaling.ice_servers)
    pc = RTCPeerConnection(rtc_configuration(ice))
    dc = pc.createDataChannel("vdvc", ordered=True)
    done = asyncio.Event()
    opened = asyncio.Event()
    tasks: list[asyncio.Task] = []

    async def send(obj: dict) -> None:
        if dc.readyState == "open":
            dc.send(json.dumps(obj, separators=(",", ":")))

    @dc.on("open")
    def _on_open():
        log.info("data channel open; tool tunnel ready")
        tunnel.last_rx = time.monotonic()
        opened.set()

    @dc.on("message")
    def _on_message(raw):
        tasks.append(asyncio.ensure_future(tunnel.handle(raw, send)))

    @dc.on("close")
    def _on_close():
        done.set()

    @pc.on("connectionstatechange")
    async def _on_state():
        log.info("peer connection %s", pc.connectionState)
        if pc.connectionState in ("failed", "closed"):
            done.set()

    async def signaling_loop():
        answered = False
        early: list[dict] = []
        try:
            async for m in signaling.messages():
                if m.type == "SDP_ANSWER" and not answered:
                    await pc.setRemoteDescription(RTCSessionDescription(sdp=m.payload["sdp"], type="answer"))
                    answered = True
                    for c in early:
                        await _add(c)
                elif m.type == "ICE_CANDIDATE":
                    if answered:
                        await _add(m.payload)
                    else:
                        early.append(m.payload)
                elif m.type in ("GO_AWAY", "RECONNECT_ICE_SERVER"):
                    log.info("signaling says %s", m.type)
                    if not opened.is_set():
                        done.set()
                elif m.type == "STATUS_RESPONSE":
                    log.warning("signaling error: %s", m.payload)
        except Exception as exc:  # noqa: BLE001
            log.info("signaling connection ended: %s", exc)
        if not opened.is_set():
            done.set()

    async def _add(payload: dict):
        cand = to_aiortc_candidate(payload)
        if cand is not None:
            with contextlib.suppress(Exception):
                await pc.addIceCandidate(cand)

    async def housekeeping():
        await opened.wait()
        await send(tunnel.hello())
        while not done.is_set():
            await send(await tunnel.state())
            if time.monotonic() - tunnel.last_rx > idle_timeout:
                log.warning("no message from the gateway for %.0f s; reconnecting", idle_timeout)
                done.set()
                break
            await asyncio.sleep(state_interval)

    sig_task = asyncio.ensure_future(signaling_loop())
    house_task = asyncio.ensure_future(housekeeping())
    try:
        await pc.setLocalDescription(await pc.createOffer())  # aiortc gathers all candidates (incl. TURN) here
        await signaling.send_offer(pc.localDescription.sdp)
        try:
            await asyncio.wait_for(opened.wait(), timeout=30)
        except asyncio.TimeoutError:
            log.warning("gateway did not answer within 30 s (is it running?)")
            return
        await signaling.close()  # no longer needed once the peer connection is up
        await done.wait()
    finally:
        for t in [sig_task, house_task, *tasks]:
            t.cancel()
        with contextlib.suppress(Exception):
            await pc.close()
        await signaling.close()


async def run_forever(make_signaling: Callable[[], Any], tunnel: ToolTunnel) -> None:
    backoff = 2.0
    while True:
        started = time.monotonic()
        try:
            await run_peer(make_signaling(), tunnel)
        except Exception:  # noqa: BLE001
            log.exception("session failed")
        if time.monotonic() - started > 60:
            backoff = 2.0
        delay = backoff + random.uniform(0, 1)
        log.info("reconnecting in %.0f s", delay)
        await asyncio.sleep(delay)
        backoff = min(backoff * 2, 30.0)


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aioice").setLevel(logging.WARNING)
    from . import specs
    from .kvs_signaling import SignalingClient

    ccu_id = os.environ.get("VDVC_CCU_ID") or os.environ.get("VDVC_THING_NAME", "ccu-sim-01")
    channel_arn = os.environ["VDVC_VEHICLE_CHANNEL_ARN"]
    tunnel = ToolTunnel(McpTools(os.environ.get("MCP_URL", "http://127.0.0.1:8765/mcp")), ccu_id, specs.ccu_tool_names())
    log.info("v2c-pipeline for %s on %s", ccu_id, channel_arn)
    asyncio.run(run_forever(lambda: SignalingClient(channel_arn, "VIEWER", client_id=ccu_id), tunnel))


if __name__ == "__main__":
    main()
