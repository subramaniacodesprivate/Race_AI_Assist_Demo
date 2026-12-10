"""Shared test rig: ESP simulator + tool2can on an in-process virtual CAN bus."""

import time
import uuid
from contextlib import contextmanager

import can

from vdvc_ccu.codec import Codec
from vdvc_ccu.esp_sim import EspSimulator
from vdvc_ccu.tool2can import Tool2Can


@contextmanager
def tool2can_rig(**kw):
    channel = f"t-{uuid.uuid4()}"
    codec = Codec()
    esp_bus = can.Bus(interface="virtual", channel=channel)
    ccu_bus = can.Bus(interface="virtual", channel=channel)
    esp = EspSimulator(esp_bus, codec, apply_delay_ms=30, cycle_ms=20)
    t2c = Tool2Can(ccu_bus, "ccu-test", codec=codec, cycle_ms=20, apply_timeout_ms=1500, **kw)
    esp.start()
    t2c.start()
    try:
        assert t2c.wait_ready(3)
        yield esp, t2c
    finally:
        t2c.stop()
        esp.stop()
        for b in (esp_bus, ccu_bus):
            b.shutdown()
        time.sleep(0.01)
