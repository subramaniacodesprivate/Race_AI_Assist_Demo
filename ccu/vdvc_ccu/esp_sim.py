"""Simulated ESP ECU.

* Listens for VDVC_Request (0x3A0), checks CRC and alive counter.
* Applies a new request (new ReqSeqId) after APPLY_DELAY_MS, unless it violates a rule.
* Sends VDVC_Status (0x3A1) and ESP_VehicleState (0x3A2) every 100 ms.
* Vehicle speed comes from a small JSON file the CAN UI can edit
  (VDVC_SIM_FILE, default /var/lib/vdvc/sim.json: {"speed_kph": 0}).
"""

from __future__ import annotations

import json
import logging
import os
import signal
import threading
import time
from pathlib import Path

import can

from . import specs
from .canbus import make_bus
from .codec import Codec

log = logging.getLogger("esp-sim")

R_NONE, R_RANGE, R_CRC, R_ALIVE, R_NOT_CONFIRMED, R_VEHICLE_STATE = 0, 1, 2, 3, 4, 5
ESP_INIT, ESP_ACTIVE, ESP_DEGRADED = 0, 1, 2


class EspSimulator:
    def __init__(self, bus: can.BusABC, codec: Codec | None = None, apply_delay_ms: int = 150, cycle_ms: int = 100, sim_file: Path | None = None):
        self.bus = bus
        self.codec = codec or Codec()
        self.apply_delay = apply_delay_ms / 1000.0
        self.cycle = cycle_ms / 1000.0
        self.sim_file = sim_file
        self.levels = specs.default_levels()
        self.applied_seq = 0
        self.rejected_seq = 0
        self.reject_reason = R_NONE
        self.state = ESP_INIT
        self.speed_kph = 0.0
        self._last_req_counter: int | None = None
        self._last_req_time = 0.0
        self._had_request = False
        self._pending: tuple[int, dict, float] | None = None  # seq, levels, apply_at
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._counter_sts = 0
        self._counter_veh = 0
        self._sim_mtime = 0.0

    # ---------------- request handling ----------------
    def on_frame(self, msg: can.Message) -> None:
        if msg.arbitration_id != self.codec.req.frame_id or msg.is_extended_id:
            return
        dec = self.codec.decode(msg.arbitration_id, bytes(msg.data))
        if dec is None:
            return
        sig = dec.signals
        seq = int(sig["ReqSeqId"])
        with self._lock:
            now = time.monotonic()
            self._last_req_time = now
            self._had_request = True
            if not dec.crc_ok:
                self._reject(seq, R_CRC)
                return
            counter = int(sig["ReqAliveCtr"])
            if self._last_req_counter is not None and counter == self._last_req_counter:
                self._reject(seq, R_ALIVE)
                return
            self._last_req_counter = counter
            if seq == 0 or seq == self.applied_seq or seq == self.rejected_seq:
                return
            if self._pending and self._pending[0] == seq:
                return
            requested = self.codec.request_levels(sig)
            reason = self._validate(requested, bool(sig["EspOffConfirmed"]))
            if reason != R_NONE:
                self._reject(seq, reason)
                return
            self._pending = (seq, requested, now + self.apply_delay)
            log.info("request seq=%d accepted, applying in %.0f ms: %s", seq, self.apply_delay * 1000, requested)

    def _validate(self, requested: dict, confirmed: bool) -> int:
        for fid, value in requested.items():
            if not 0 <= value <= 10:
                return R_RANGE
            f = specs.function_by_id(fid)
            if value < f.min_without_confirmation and value != self.levels[fid]:
                if not confirmed:
                    return R_NOT_CONFIRMED
                if f.max_speed_kph_for_off is not None and self.speed_kph > f.max_speed_kph_for_off:
                    return R_VEHICLE_STATE
        return R_NONE

    def _reject(self, seq: int, reason: int) -> None:
        if seq != 0 and (seq != self.rejected_seq or reason != self.reject_reason):
            log.warning("request seq=%d rejected: reason=%d", seq, reason)
        self.rejected_seq = seq
        self.reject_reason = reason

    # ---------------- cyclic tasks ----------------
    def tick(self) -> None:
        now = time.monotonic()
        with self._lock:
            if self._pending and now >= self._pending[2]:
                seq, levels, _ = self._pending
                self.levels = levels
                self.applied_seq = seq
                self._pending = None
                log.info("applied seq=%d: %s", seq, levels)
            if self._had_request and now - self._last_req_time > 1.0:
                self.state = ESP_DEGRADED
            else:
                self.state = ESP_ACTIVE
            self._counter_sts = (self._counter_sts + 1) % 16
            self._counter_veh = (self._counter_veh + 1) % 16
            sts = self.codec.encode_status(self.levels, self.applied_seq, self.state, self.reject_reason, self.rejected_seq, self._counter_sts)
            veh = self.codec.encode_vehicle_state(self.speed_kph, 0.0, self._counter_veh)
        self.bus.send(can.Message(arbitration_id=self.codec.sts.frame_id, data=sts, is_extended_id=False))
        self.bus.send(can.Message(arbitration_id=self.codec.veh.frame_id, data=veh, is_extended_id=False))

    def _read_sim_file(self) -> None:
        if not self.sim_file or not self.sim_file.exists():
            return
        try:
            mtime = self.sim_file.stat().st_mtime
            if mtime == self._sim_mtime:
                return
            self._sim_mtime = mtime
            data = json.loads(self.sim_file.read_text())
            speed = float(data.get("speed_kph", 0))
            with self._lock:
                self.speed_kph = max(0.0, min(speed, 400.0))
            log.info("simulated speed set to %.1f km/h", self.speed_kph)
        except (OSError, ValueError) as exc:
            log.warning("cannot read sim file: %s", exc)

    # ---------------- run loops ----------------
    def _rx_loop(self) -> None:
        while not self._stop.is_set():
            msg = self.bus.recv(timeout=0.2)
            if msg is not None:
                self.on_frame(msg)

    def _tx_loop(self) -> None:
        next_t = time.monotonic()
        last_sim_check = 0.0
        while not self._stop.is_set():
            self.tick()
            if time.monotonic() - last_sim_check > 1.0:
                self._read_sim_file()
                last_sim_check = time.monotonic()
            next_t += self.cycle
            time.sleep(max(0.0, next_t - time.monotonic()))

    def start(self) -> None:
        self._threads = [threading.Thread(target=self._rx_loop, daemon=True, name="esp-rx"), threading.Thread(target=self._tx_loop, daemon=True, name="esp-tx")]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self._stop.set()
        for t in getattr(self, "_threads", []):
            t.join(timeout=1)


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
    sim_file = Path(os.environ.get("VDVC_SIM_FILE", "/var/lib/vdvc/sim.json"))
    sim = EspSimulator(make_bus(), apply_delay_ms=int(os.environ.get("APPLY_DELAY_MS", "150")), sim_file=sim_file)
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    sim.start()
    log.info("ESP simulator running, default levels %s", sim.levels)
    stop.wait()
    sim.stop()


if __name__ == "__main__":
    main()
