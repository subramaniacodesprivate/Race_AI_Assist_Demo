"""Phone sessions: the Android app connects as VIEWER on the vdvc-voice channel.

    phone mic --Opus/WebRTC--> MicResampler --16 kHz LPCM--> Nova 2 Sonic
    phone speaker <--Opus/WebRTC-- SpeakerTrack <--24 kHz LPCM-- Nova 2 Sonic
    Nova 2 Sonic toolUse --> vehicle tools: VehicleLink (data channel to the CCU, tool2can-MCP)
                         --> consult_reasoner: Claude Sonnet
    transcripts, tool results, vehicle state --> phone data channel "vdvc"
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import Any, Callable

from aiortc import RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError

from . import specs
from .audio import MicResampler, SpeakerTrack
from .kvs_signaling import rtc_configuration, to_aiortc_candidate
from .vehicle import VehicleLink

log = logging.getLogger("phone")

MAX_MESSAGE = 16 * 1024
SonicFactory = Callable[[Any, str], Any]  # (handler, system_prompt) -> SonicSession-like


def system_prompt_with_state(state: dict | None, online: bool) -> str:
    base = specs.system_prompt()
    if not online or not state:
        return base + "\n\nThe vehicle is currently NOT connected. Tell the driver if they ask for a change."
    levels = state.get("levels") or {}
    return base + "\n\nVehicle right now (for context, do not read out unless asked): " + json.dumps(levels, sort_keys=True)


class PhoneSession:
    def __init__(self, client_id: str, *, vehicle: VehicleLink, reasoner: Any, sonic_factory: SonicFactory, session_max_s: int, on_done: Callable[["PhoneSession"], None]):
        self.client_id = client_id
        self.vehicle = vehicle
        self.reasoner = reasoner
        self.sonic_factory = sonic_factory
        self.session_max_s = session_max_s
        self.on_done = on_done
        self.pc: RTCPeerConnection | None = None
        self.dc = None
        self.speaker = SpeakerTrack()
        self.sonic = None
        self._tasks: list[asyncio.Task] = []
        self._closed = False
        self._outbox: list[dict] = []
        self._unlisten: Callable[[], None] | None = None
        self.started_at = time.monotonic()
        self.stats = {"audio_in_chunks": 0, "audio_out_bytes": 0, "tools": 0}

    # ---------------- WebRTC
    async def handle_offer(self, sdp: str, ice_servers: list[dict]) -> str:
        pc = self.pc = RTCPeerConnection(rtc_configuration(ice_servers))

        @pc.on("track")
        def _on_track(track):
            if track.kind == "audio":
                pc.addTrack(self.speaker)
                self._tasks.append(asyncio.ensure_future(self._consume_mic(track)))

        @pc.on("datachannel")
        def _on_dc(channel):
            self.dc = channel

            @channel.on("message")
            def _on_msg(raw):
                self._tasks.append(asyncio.ensure_future(self._on_phone_message(raw)))

            for m in self._outbox:
                self._send_now(m)
            self._outbox.clear()

        @pc.on("connectionstatechange")
        async def _on_state():
            log.info("phone %s peer connection %s", self.client_id, pc.connectionState)
            if pc.connectionState == "connected" and self.sonic is None:
                self._tasks.append(asyncio.ensure_future(self._start_sonic()))
            elif pc.connectionState in ("failed", "closed"):
                await self.close("connection " + pc.connectionState)

        await pc.setRemoteDescription(RTCSessionDescription(sdp=sdp, type="offer"))
        await pc.setLocalDescription(await pc.createAnswer())
        return pc.localDescription.sdp

    async def add_candidate(self, payload: dict) -> None:
        cand = to_aiortc_candidate(payload)
        if cand is not None and self.pc is not None:
            with contextlib.suppress(Exception):
                await self.pc.addIceCandidate(cand)

    def send(self, obj: dict) -> None:
        if self.dc is not None and self.dc.readyState == "open":
            self._send_now(obj)
        elif len(self._outbox) < 50:
            self._outbox.append(obj)

    def _send_now(self, obj: dict) -> None:
        with contextlib.suppress(Exception):
            self.dc.send(json.dumps(obj, separators=(",", ":")))

    # ---------------- Nova Sonic
    async def _start_sonic(self) -> None:
        self.send({"type": "session", "status": "connecting", "detail": "starting the speech model"})
        try:
            self.sonic = self.sonic_factory(self, system_prompt_with_state(self.vehicle.state, self.vehicle.online))
            await self.sonic.start()
        except Exception as exc:  # noqa: BLE001
            log.exception("Nova Sonic start failed")
            self.send({"type": "session", "status": "error", "detail": f"speech model unavailable: {type(exc).__name__}"})
            await self.close("sonic start failed")
            return
        self._unlisten = self.vehicle.add_listener(lambda st, online: self.send({"type": "state", "state": st, "vehicle_online": online}))
        self.send({"type": "state", "state": self.vehicle.state or {}, "vehicle_online": self.vehicle.online})
        self.send({"type": "session", "status": "ready", "detail": "listening", "max_s": self.session_max_s})
        self._tasks.append(asyncio.ensure_future(self._session_timer()))

    async def _session_timer(self) -> None:
        await asyncio.sleep(self.session_max_s)
        self.send({"type": "session", "status": "ended", "detail": "time limit reached, tap Talk to continue"})
        await asyncio.sleep(0.5)
        await self.close("time limit")

    async def _consume_mic(self, track) -> None:
        resampler = MicResampler()
        try:
            while True:
                frame = await track.recv()
                if self.sonic is None:
                    continue
                for chunk in resampler.push(frame):
                    self.stats["audio_in_chunks"] += 1
                    await self.sonic.send_audio(chunk)
        except MediaStreamError:
            pass
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("microphone stream failed")

    # SonicHandler callbacks
    async def on_audio(self, pcm24k: bytes) -> None:
        self.stats["audio_out_bytes"] += len(pcm24k)
        self.speaker.feed(pcm24k)

    async def on_transcript(self, role: str, text: str, final: bool) -> None:
        log.info("%s: %s", role, text)
        self.send({"type": "transcript", "role": role, "text": text, "final": final})

    async def on_interrupted(self) -> None:
        self.speaker.flush()

    async def on_tool_use(self, tool_use_id: str, name: str, args: dict) -> None:
        self._tasks.append(asyncio.ensure_future(self._run_tool(tool_use_id, name, args)))

    async def on_closed(self, error: str | None) -> None:
        if not self._closed:
            self.send({"type": "session", "status": "error" if error else "ended", "detail": error or "speech session ended"})
            await self.close(error or "sonic ended")

    async def _run_tool(self, tool_use_id: str, name: str, args: dict) -> None:
        t0 = time.monotonic()
        self.stats["tools"] += 1
        if name == "consult_reasoner":
            result = await self.reasoner.ask(str(args.get("question", "")), str(args.get("conditions", "")), self.vehicle.state)
        elif name in specs.vehicle_tool_names():
            result = await self.vehicle.call_tool(name, args, call_id=tool_use_id)
        else:
            result = {"status": "error", "message": f"unknown tool {name}"}
        latency = int((time.monotonic() - t0) * 1000)
        log.info("tool %s %s -> %s in %d ms", name, json.dumps(args), result.get("status"), latency)
        if self.sonic is not None:
            with contextlib.suppress(Exception):
                await self.sonic.send_tool_result(tool_use_id, result)
        self.send({"type": "tool", "name": name, "input": args, "result": result, "latency_ms": latency})

    # ---------------- phone messages
    async def _on_phone_message(self, raw) -> None:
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
            log.info("phone %s hello %s", self.client_id, {k: msg.get(k) for k in ("app_version", "locale")})
        elif mtype == "text" and self.sonic is not None:
            text = str(msg.get("text", ""))[:500].strip()
            if text:
                await self.on_transcript("USER", text, True)
                await self.sonic.send_text(text)
        elif mtype == "end":
            await self.close("ended by the driver")
        elif mtype == "ping":
            self.send({"type": "pong", "ts_ms": msg.get("ts_ms")})

    async def close(self, reason: str) -> None:
        if self._closed:
            return
        self._closed = True
        log.info("phone %s session closed: %s (stats %s)", self.client_id, reason, self.stats)
        if self._unlisten:
            self._unlisten()
        if self.sonic is not None:
            with contextlib.suppress(Exception):
                await self.sonic.close()
        current = asyncio.current_task()
        for t in self._tasks:
            if t is not current:
                t.cancel()
        self.speaker.stop()
        if self.pc is not None:
            with contextlib.suppress(Exception):
                await self.pc.close()
        self.on_done(self)


class PhoneHub:
    """Signaling hub for the vdvc-voice channel: one PhoneSession per viewer client id."""

    def __init__(self, *, vehicle: VehicleLink, reasoner: Any, sonic_factory: SonicFactory, max_sessions: int = 2, session_max_s: int = 450):
        self.vehicle = vehicle
        self.reasoner = reasoner
        self.sonic_factory = sonic_factory
        self.max_sessions = max_sessions
        self.session_max_s = session_max_s
        self.sessions: dict[str, PhoneSession] = {}

    async def handle_offer(self, client_id: str, sdp: str, ice_servers: list[dict]) -> str | None:
        old = self.sessions.get(client_id)
        if old is not None:
            await old.close("replaced by a new connection")
        if len(self.sessions) >= self.max_sessions:
            log.warning("rejecting phone %s: %d sessions already active", client_id, len(self.sessions))
            return None
        s = PhoneSession(client_id, vehicle=self.vehicle, reasoner=self.reasoner, sonic_factory=self.sonic_factory, session_max_s=self.session_max_s, on_done=self._done)
        self.sessions[client_id] = s
        try:
            return await s.handle_offer(sdp, ice_servers)
        except Exception:
            await s.close("bad offer")
            raise

    def _done(self, s: PhoneSession) -> None:
        if self.sessions.get(s.client_id) is s:
            del self.sessions[s.client_id]

    async def add_candidate(self, client_id: str, payload: dict) -> None:
        s = self.sessions.get(client_id)
        if s is not None:
            await s.add_candidate(payload)

    async def close(self) -> None:
        for s in list(self.sessions.values()):
            await s.close("gateway shutdown")
