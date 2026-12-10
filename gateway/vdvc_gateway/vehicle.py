"""Tool tunnel to the vehicle: the CCU's v2c-pipeline connects as VIEWER on the vdvc-vehicle
channel; tool calls and results travel over its WebRTC data channel (specs/webrtc/README.md)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from typing import Callable

from aiortc import RTCPeerConnection, RTCSessionDescription

from .kvs_signaling import rtc_configuration, to_aiortc_candidate

log = logging.getLogger("vehicle")

MAX_MESSAGE = 16 * 1024


class VehiclePeer:
    def __init__(self, client_id: str, pc: RTCPeerConnection):
        self.client_id = client_id
        self.pc = pc
        self.dc = None
        self.last_rx = time.monotonic()
        self.hello: dict = {}
        self.pending: dict[str, asyncio.Future] = {}

    @property
    def ready(self) -> bool:
        return self.dc is not None and self.dc.readyState == "open"

    def send(self, obj: dict) -> None:
        if self.ready:
            self.dc.send(json.dumps(obj, separators=(",", ":")))


class VehicleLink:
    def __init__(self, allowed_ids: list[str], tool_timeout_s: float = 6.0, ping_s: float = 5.0, stale_s: float = 15.0):
        self.allowed_ids = set(allowed_ids)
        self.tool_timeout_s = tool_timeout_s
        self.ping_s = ping_s
        self.stale_s = stale_s
        self.peer: VehiclePeer | None = None
        self.state: dict | None = None
        self.state_ts = 0.0
        self._listeners: list[Callable[[dict, bool], None]] = []
        self._ping_task: asyncio.Task | None = None

    # ---------------- status
    @property
    def online(self) -> bool:
        p = self.peer
        return bool(p and p.ready and time.monotonic() - p.last_rx < self.stale_s)

    def add_listener(self, fn: Callable[[dict, bool], None]) -> Callable[[], None]:
        self._listeners.append(fn)
        return lambda: self._listeners.remove(fn) if fn in self._listeners else None

    def _notify(self) -> None:
        for fn in list(self._listeners):
            with contextlib.suppress(Exception):
                fn(self.state or {}, self.online)

    # ---------------- signaling hub interface
    async def handle_offer(self, client_id: str, sdp: str, ice_servers: list[dict]) -> str | None:
        if client_id not in self.allowed_ids:
            log.warning("ignoring offer from unknown vehicle client %r", client_id)
            return None
        if self.peer is not None:
            log.info("vehicle %s reconnects; closing the previous connection", client_id)
            await self._close_peer(self.peer)
        pc = RTCPeerConnection(rtc_configuration(ice_servers))
        peer = VehiclePeer(client_id, pc)
        self.peer = peer

        @pc.on("datachannel")
        def _on_dc(channel):
            peer.dc = channel
            peer.last_rx = time.monotonic()
            log.info("vehicle %s data channel %s open", client_id, channel.label)

            @channel.on("message")
            def _on_msg(raw):
                self._on_message(peer, raw)

            @channel.on("close")
            def _on_close():
                log.info("vehicle %s data channel closed", client_id)
                self._fail_pending(peer, "vehicle disconnected")
                self._notify()

        @pc.on("connectionstatechange")
        async def _on_state():
            log.info("vehicle %s peer connection %s", client_id, pc.connectionState)
            if pc.connectionState in ("failed", "closed"):
                self._fail_pending(peer, "vehicle connection lost")
                if self.peer is peer:
                    self._notify()

        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="offer"))
        await pc.setLocalDescription(await pc.createAnswer())
        if self._ping_task is None or self._ping_task.done():
            self._ping_task = asyncio.ensure_future(self._ping_loop())
        return pc.localDescription.sdp

    async def add_candidate(self, client_id: str, payload: dict) -> None:
        p = self.peer
        if p is None or p.client_id != client_id:
            return
        cand = to_aiortc_candidate(payload)
        if cand is not None:
            with contextlib.suppress(Exception):
                await p.pc.addIceCandidate(cand)

    # ---------------- messages
    def _on_message(self, peer: VehiclePeer, raw) -> None:
        peer.last_rx = time.monotonic()
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        if len(raw) > MAX_MESSAGE:
            return
        try:
            msg = json.loads(raw)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        mtype = msg.get("type")
        if mtype == "hello":
            peer.hello = msg
            log.info("vehicle hello: %s", {k: msg.get(k) for k in ("ccu_id", "version", "tools")})
        elif mtype == "state" and isinstance(msg.get("state"), dict):
            self.state, self.state_ts = msg["state"], time.monotonic()
            self._notify()
        elif mtype == "tool_result":
            fut = peer.pending.pop(str(msg.get("id", "")), None)
            if fut is not None and not fut.done():
                fut.set_result(msg.get("result") if isinstance(msg.get("result"), dict) else {"status": "error", "message": "malformed result"})
        elif mtype == "ping":
            peer.send({"type": "pong", "ts_ms": msg.get("ts_ms")})

    def _fail_pending(self, peer: VehiclePeer, reason: str) -> None:
        for fut in peer.pending.values():
            if not fut.done():
                fut.set_result({"status": "error", "message": f"The vehicle is offline ({reason}); nothing was changed."})
        peer.pending.clear()

    async def call_tool(self, name: str, args: dict, call_id: str | None = None) -> dict:
        peer = self.peer
        if peer is None or not peer.ready:
            return {"status": "error", "message": "The vehicle is offline (CCU not connected); nothing was changed."}
        call_id = call_id or str(uuid.uuid4())
        fut = asyncio.get_running_loop().create_future()
        peer.pending[call_id] = fut
        peer.send({"type": "tool_call", "id": call_id, "name": name, "input": args, "issued_at_ms": int(time.time() * 1000)})
        try:
            return await asyncio.wait_for(fut, self.tool_timeout_s)
        except asyncio.TimeoutError:
            peer.pending.pop(call_id, None)
            return {"status": "timeout", "message": "The vehicle did not answer in time; the change may not have been applied."}

    async def _ping_loop(self) -> None:
        while True:
            await asyncio.sleep(self.ping_s)
            p = self.peer
            if p is not None and p.ready:
                p.send({"type": "ping", "ts_ms": int(time.time() * 1000)})

    async def _close_peer(self, peer: VehiclePeer) -> None:
        self._fail_pending(peer, "replaced")
        with contextlib.suppress(Exception):
            await peer.pc.close()

    async def close(self) -> None:
        if self._ping_task:
            self._ping_task.cancel()
        if self.peer:
            await self._close_peer(self.peer)
