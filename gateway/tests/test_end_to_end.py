"""Whole v2 chain on one machine, without AWS:

    phone (aiortc, sine-wave "voice" + data channel)
      -> WebRTC -> gateway PhoneHub -> FakeSonic (scripted Nova Sonic)
      -> toolUse -> VehicleLink -> WebRTC data channel -> CCU v2c-pipeline (real code)
      -> tool2can-MCP (in memory) -> virtual CAN -> ESP simulator
    and back: tool result -> Sonic -> 24 kHz audio -> SpeakerTrack -> WebRTC -> phone.

KVS signaling is replaced by in-memory queues with the same interface.
"""

import asyncio
import fractions
import json
import math
import sys
import time
from pathlib import Path

import av
import pytest
from aiortc import MediaStreamTrack, RTCPeerConnection, RTCSessionDescription

from vdvc_gateway.kvs_signaling import SignalingMessage
from vdvc_gateway.phone import PhoneHub
from vdvc_gateway.server import run_master
from vdvc_gateway.vehicle import VehicleLink

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ccu"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ccu" / "tests"))
from rig import tool2can_rig  # noqa: E402
from vdvc_ccu import specs as ccu_specs  # noqa: E402
from vdvc_ccu.mcp_server import build_server  # noqa: E402
from vdvc_ccu.v2c_pipeline import McpTools, ToolTunnel, run_peer  # noqa: E402


# ------------------------------------------------------------------ in-memory KVS
class FakeChannel:
    def __init__(self):
        self.to_master: asyncio.Queue = asyncio.Queue()
        self.to_viewer: dict[str, asyncio.Queue] = {}


class FakeMaster:
    def __init__(self, ch):
        self.ch = ch

    async def connect(self):
        pass

    async def close(self):
        pass

    def ice_servers(self):
        return []

    async def messages(self):
        while True:
            yield await self.ch.to_master.get()

    async def send_answer(self, sdp, recipient):
        await self.ch.to_viewer[recipient].put(SignalingMessage("SDP_ANSWER", {"type": "answer", "sdp": sdp}, ""))


class FakeViewer:
    def __init__(self, ch, client_id):
        self.ch, self.client_id = ch, client_id

    async def connect(self):
        self.ch.to_viewer[self.client_id] = asyncio.Queue()

    async def close(self):
        pass

    def ice_servers(self):
        return []

    async def messages(self):
        while True:
            yield await self.ch.to_viewer[self.client_id].get()

    async def send_offer(self, sdp):
        await self.ch.to_master.put(SignalingMessage("SDP_OFFER", {"type": "offer", "sdp": sdp}, self.client_id))


# ------------------------------------------------------------------ scripted Nova Sonic
class FakeSonic:
    """After ~0.5 s of microphone audio: hears 'set traction control to six' and calls the tool.
    After the tool result: speaks (a 440 Hz tone) and says the result."""

    instances: list = []

    def __init__(self, handler, system_prompt):
        self.h = handler
        self.system_prompt = system_prompt
        self.audio_chunks = 0
        self.results = []
        self.texts = []
        self.fired = False
        FakeSonic.instances.append(self)

    async def start(self):
        pass

    async def send_audio(self, pcm):
        assert len(pcm) == 1024  # 32 ms @ 16 kHz mono s16
        self.audio_chunks += 1
        if self.audio_chunks == 15 and not self.fired:
            self.fired = True
            await self.h.on_transcript("USER", "set traction control to six", True)
            await self.h.on_tool_use("tu-1", "adjust_vehicle_dynamics", {"changes": [{"function": "traction_control", "mode": "set", "value": 6}]})

    async def send_text(self, text):
        self.texts.append(text)
        await self.h.on_tool_use("tu-2", "get_current_settings", {})

    async def send_tool_result(self, tool_use_id, result):
        self.results.append((tool_use_id, result))
        tone = b"".join(int(8000 * math.sin(2 * math.pi * 440 * i / 24000)).to_bytes(2, "little", signed=True) for i in range(12000))
        await self.h.on_audio(tone)
        await self.h.on_transcript("ASSISTANT", result.get("message", ""), True)

    async def close(self):
        pass


class SineTrack(MediaStreamTrack):
    kind = "audio"

    def __init__(self):
        super().__init__()
        self.pts = 0
        self.t0 = None

    async def recv(self):
        if self.t0 is None:
            self.t0 = time.time()
        else:
            self.pts += 960
            wait = self.t0 + self.pts / 48000 - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
        pcm = b"".join(int(3000 * math.sin(2 * math.pi * 300 * (self.pts + i) / 48000)).to_bytes(2, "little", signed=True) for i in range(960))
        f = av.AudioFrame(format="s16", layout="mono", samples=960)
        f.planes[0].update(pcm)
        f.sample_rate, f.pts, f.time_base = 48000, self.pts, fractions.Fraction(1, 48000)
        return f


async def wait_for(pred, timeout=15.0, what="condition"):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"timeout waiting for {what}")


@pytest.mark.timeout(90)
def test_phone_to_can_and_back():
    with tool2can_rig() as (esp, t2c):
        asyncio.run(_scenario(esp, t2c))


async def _scenario(esp, t2c):
    voice, vehicle_ch = FakeChannel(), FakeChannel()
    vehicle = VehicleLink(["ccu-sim-01"], tool_timeout_s=6)
    hub = PhoneHub(vehicle=vehicle, reasoner=None, sonic_factory=FakeSonic, max_sessions=1, session_max_s=120)
    masters = [asyncio.ensure_future(run_master(FakeMaster(vehicle_ch), vehicle, "vehicle")), asyncio.ensure_future(run_master(FakeMaster(voice), hub, "voice"))]

    # CCU side: the real v2c-pipeline peer, MCP client in memory
    tunnel = ToolTunnel(McpTools(build_server(t2c)), "ccu-sim-01", ccu_specs.ccu_tool_names())
    ccu_task = asyncio.ensure_future(run_peer(FakeViewer(vehicle_ch, "ccu-sim-01"), tunnel, state_interval=0.5))
    await wait_for(lambda: vehicle.online and vehicle.state, what="vehicle online")
    assert vehicle.state["levels"]["traction_control"] == 4

    # an impostor on the vehicle channel is ignored
    assert await vehicle.handle_offer("phone-evil", "v=0", []) is None

    # Phone side
    pc = RTCPeerConnection()
    pc.addTrack(SineTrack())
    dc = pc.createDataChannel("vdvc")
    inbox: list[dict] = []
    peak = {"max": 0}

    @dc.on("message")
    def _m(raw):
        inbox.append(json.loads(raw))

    @pc.on("track")
    def _t(track):
        async def consume():
            while True:
                try:
                    fr = await track.recv()
                except Exception:
                    return
                b = bytes(fr.planes[0])[: fr.samples * 2 * len(fr.layout.channels)]
                for i in range(0, len(b) - 1, 64):
                    peak["max"] = max(peak["max"], abs(int.from_bytes(b[i : i + 2], "little", signed=True)))

        asyncio.ensure_future(consume())

    phone_sig = FakeViewer(voice, "phone-test")
    await phone_sig.connect()
    await pc.setLocalDescription(await pc.createOffer())
    await phone_sig.send_offer(pc.localDescription.sdp)
    answer = await asyncio.wait_for(voice.to_viewer["phone-test"].get(), 10)
    await pc.setRemoteDescription(RTCSessionDescription(sdp=answer.payload["sdp"], type="answer"))
    await wait_for(lambda: dc.readyState == "open", what="phone data channel")
    dc.send(json.dumps({"type": "hello", "role": "phone", "app_version": "test"}))

    await wait_for(lambda: any(m["type"] == "session" and m["status"] == "ready" for m in inbox), what="session ready")
    sonic = FakeSonic.instances[-1]
    assert "Vehicle right now" in sonic.system_prompt and '"traction_control": 4' in sonic.system_prompt

    # spoken command -> tool call -> CAN -> ESP applied -> result back to Sonic and phone
    await wait_for(lambda: any(m["type"] == "tool" for m in inbox), timeout=20, what="tool result on phone")
    tool = next(m for m in inbox if m["type"] == "tool")
    assert tool["name"] == "adjust_vehicle_dynamics" and tool["result"]["status"] == "applied", tool
    assert tool["result"]["levels"]["traction_control"] == 6 and esp.levels["traction_control"] == 6
    assert sonic.results[0][0] == "tu-1" and sonic.results[0][1]["status"] == "applied"
    assert any(m["type"] == "transcript" and m["role"] == "USER" for m in inbox)
    await wait_for(lambda: any(m["type"] == "state" and m["state"].get("levels", {}).get("traction_control") == 6 for m in inbox), what="state update")
    await wait_for(lambda: peak["max"] > 2000, what="assistant audio on the phone")

    # typed text path
    dc.send(json.dumps({"type": "text", "text": "what are my settings"}))
    await wait_for(lambda: len(sonic.results) >= 2, what="typed command")
    assert sonic.texts == ["what are my settings"] and sonic.results[1][1]["status"] == "ok"

    # end of session
    dc.send(json.dumps({"type": "end"}))
    await wait_for(lambda: not hub.sessions, what="session closed")

    await pc.close()
    ccu_task.cancel()
    for t in masters:
        t.cancel()
    await vehicle.close()
    await tunnel.tools.close()
