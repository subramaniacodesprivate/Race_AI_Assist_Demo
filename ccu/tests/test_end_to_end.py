"""Bridge + ESP simulator + CAN UI model on an in-process virtual CAN bus.

Replays the five demo commands from docs/demo-script.md exactly as the cloud
backend would publish them, and checks the acknowledgements.
"""

import json
import threading
import time
import uuid

import can
import pytest

from vdvc_ccu.bridge import Bridge
from vdvc_ccu.can_ui import TraceModel
from vdvc_ccu.codec import Codec
from vdvc_ccu.esp_sim import EspSimulator


class Collector:
    def __init__(self):
        self.msgs = []
        self.lock = threading.Lock()

    def __call__(self, topic, body, qos):
        with self.lock:
            self.msgs.append((topic, json.loads(json.dumps(body))))

    def acks(self, cmd_id):
        with self.lock:
            return [b for t, b in self.msgs if t.endswith("/ack") and b["cmd_id"] == cmd_id]

    def wait_status(self, cmd_id, statuses, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            for a in self.acks(cmd_id):
                if a["status"] in statuses:
                    return a
            time.sleep(0.02)
        raise AssertionError(f"no {statuses} ack for {cmd_id}: {self.acks(cmd_id)}")


@pytest.fixture
def rig():
    channel = f"t-{uuid.uuid4()}"
    codec = Codec()
    esp_bus = can.Bus(interface="virtual", channel=channel)
    ccu_bus = can.Bus(interface="virtual", channel=channel)
    ui_bus = can.Bus(interface="virtual", channel=channel)
    esp = EspSimulator(esp_bus, codec, apply_delay_ms=50, cycle_ms=20)
    pub = Collector()
    bridge = Bridge(ccu_bus, "ccu-test", pub, codec, cycle_ms=20, apply_timeout_ms=1500)
    model = TraceModel(codec)
    stop = threading.Event()

    def ui_loop():
        while not stop.is_set():
            m = ui_bus.recv(timeout=0.1)
            if m:
                model.on_frame(m)

    t = threading.Thread(target=ui_loop, daemon=True)
    esp.start()
    bridge.start()
    t.start()
    end = time.time() + 2
    while not bridge.can_ok() and time.time() < end:
        time.sleep(0.02)
    assert bridge.can_ok()
    yield esp, bridge, pub, model
    stop.set()
    bridge.stop()
    esp.stop()
    for b in (esp_bus, ccu_bus, ui_bus):
        b.shutdown()


_seq = iter(range(1, 256))


def cmd(levels=None, confirmed=False, ctype="set_levels", target=None, expires_in_ms=10000):
    now = int(time.time() * 1000)
    body = {"schema": "vdvc.cmd.v1", "cmd_id": str(uuid.uuid4()), "seq": next(_seq), "type": ctype, "issued_at_ms": now, "expires_at_ms": now + expires_in_ms, "confirmed": confirmed, "source": "test"}
    if levels:
        body["levels"] = levels
    if target:
        body["target_cmd_id"] = target
    return body


def send(bridge, body):
    bridge.handle_command(json.dumps(body).encode())
    return body["cmd_id"]


def test_five_demo_commands(rig):
    esp, bridge, pub, model = rig
    assert esp.levels == {"balance": 5, "brake_balance": 6, "steering_response": 7, "traction_control": 4, "esp_stabilization": 2}

    # 1. "Set traction control to level six"
    c1 = send(bridge, cmd({"traction_control": 6}))
    a1 = pub.wait_status(c1, {"applied"})
    assert a1["applied_levels"]["traction_control"] == 6
    assert a1["can"]["request_id"] == "0x3A0" and a1["can"]["changed_signals"] == {"TrcCtrlLvlReq": [4, 6]}

    # 2. "Increase brake balance by two" (backend resolves 6 + 2 = 8)
    c2 = send(bridge, cmd({"brake_balance": 8}))
    assert pub.wait_status(c2, {"applied"})["applied_levels"]["brake_balance"] == 8

    # 3. "Car understeers, sharper steering" -> steering_response 7 -> 8
    c3 = send(bridge, cmd({"steering_response": 8}))
    pub.wait_status(c3, {"applied"})

    # 4. "Activate the wet track setup" -> preset, five signals in one frame
    wet = {"balance": 4, "brake_balance": 5, "steering_response": 6, "traction_control": 8, "esp_stabilization": 6}
    c4 = send(bridge, cmd(wet))
    a4 = pub.wait_status(c4, {"applied"})
    assert a4["applied_levels"] == wet and len(a4["can"]["changed_signals"]) == 5

    # 5a. "Switch ESP stabilization off" without confirmation -> rejected by the CCU gate
    c5 = send(bridge, cmd({"esp_stabilization": 0}))
    assert "confirmation" in pub.wait_status(c5, {"rejected"})["reason"]
    # 5b. after "confirm" the backend re-sends with confirmed=true -> applied
    c6 = send(bridge, cmd({"esp_stabilization": 0}, confirmed=True))
    assert pub.wait_status(c6, {"applied"})["applied_levels"]["esp_stabilization"] == 0

    snap = model.snapshot(0)
    kinds = [e["kind"] for e in snap["events"]]
    assert kinds.count("request") >= 5 and kinds.count("status") >= 5
    assert snap["esp"]["levels"][4]["value"] == 0


def test_duplicate_and_expired(rig):
    _, bridge, pub, _ = rig
    body = cmd({"balance": 6})
    send(bridge, body)
    send(bridge, body)  # QoS1 redelivery
    pub.wait_status(body["cmd_id"], {"applied"})
    assert len([a for a in pub.acks(body["cmd_id"]) if a["status"] == "received"]) == 1
    late = cmd({"balance": 7}, expires_in_ms=-1)
    send(bridge, late)
    assert pub.wait_status(late["cmd_id"], {"expired"})


def test_esp_off_blocked_above_speed_limit(rig):
    esp, bridge, pub, _ = rig
    esp.speed_kph = 120.0
    time.sleep(0.1)
    c = send(bridge, cmd({"esp_stabilization": 0}, confirmed=True))
    assert "km/h" in pub.wait_status(c, {"rejected"})["reason"]


def test_cancel_rolls_back(rig):
    esp, bridge, pub, _ = rig
    c1 = send(bridge, cmd({"traction_control": 9}))
    pub.wait_status(c1, {"applied"})
    c2 = send(bridge, cmd(ctype="cancel", target=c1))
    pub.wait_status(c2, {"applied"})
    pub.wait_status(c1, {"cancelled"})
    assert esp.levels["traction_control"] == 4


def test_invalid_command_rejected(rig):
    _, bridge, pub, _ = rig
    body = cmd({"traction_control": 11})
    send(bridge, body)
    assert "0..10" in pub.wait_status(body["cmd_id"], {"rejected"})["reason"]
