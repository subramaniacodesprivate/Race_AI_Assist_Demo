"""CCU bridge: level commands -> CAN requests, ESP status -> acks and state.

Used by tool2can-MCP (tool2can.py). In v1 the commands came over MQTT; the command and ack
dictionaries keep the same shape (vdvc.cmd.v1 / vdvc.ack.v1), so the CAN logic is unchanged.

Flow for one command:
  1. Command from tool2can (may arrive twice; duplicates by cmd_id are ignored)
  2. Gate: schema, duplicate cmd_id, expiry, ESP reachable, confirmation and vehicle-state rules
  3. Update the cyclic VDVC_Request (0x3A0) with the new levels and a new ReqSeqId
  4. Publish ack "received"
  5. Wait for VDVC_Status (0x3A1) with AppliedSeqId == seq and matching levels -> ack "applied"
     or RejectedSeqId == seq -> ack "rejected", or no answer in time -> ack "timeout"
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable

import can

from . import specs
from .codec import ESP_STATES, REJECT_REASONS, Codec, hexdump

log = logging.getLogger("ccu-bridge")

Publisher = Callable[[str, dict, int], None]


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class Pending:
    cmd_id: str
    seq: int
    levels: dict
    issued_at_ms: int
    received_at: float
    first_tx_data: bytes | None = None
    first_tx_time: float | None = None
    changed: dict = field(default_factory=dict)
    is_cancel_of: str | None = None
    cloud_to_ccu_ms: int = 0


class Bridge:
    def __init__(self, bus: can.BusABC, thing_name: str, publisher: Publisher, codec: Codec | None = None, cycle_ms: int = 100, apply_timeout_ms: int = 1500, status_timeout_ms: int = 500):
        self.bus = bus
        self.thing = thing_name
        self.publish = publisher
        self.codec = codec or Codec()
        self.cycle = cycle_ms / 1000.0
        self.apply_timeout = apply_timeout_ms / 1000.0
        self.status_timeout = status_timeout_ms / 1000.0
        self.topic_ack = f"vdvc/v1/{thing_name}/ack"
        self.topic_state = f"vdvc/v1/{thing_name}/state"
        self.topic_cmd = f"vdvc/v1/{thing_name}/cmd"

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._history: OrderedDict[str, dict] = OrderedDict()  # cmd_id -> previous levels (for cancel)
        self.request_levels: dict | None = None  # None until first status received
        self.request_seq = 0
        self.request_confirmed = False
        self._counter = 0
        self.status_levels: dict | None = None
        self.status_signals: dict = {}
        self.status_raw = b""
        self.status_time = 0.0
        self.speed_kph = 0.0
        self.pending: dict[int, Pending] = {}
        self._last_state_pub = 0.0
        self._last_state_key = None

    # ================= command handling =================
    def handle_command(self, payload: bytes) -> None:
        try:
            cmd = json.loads(payload)
        except ValueError:
            log.warning("ignoring non-JSON command")
            return
        if not isinstance(cmd, dict):
            return
        cmd_id = str(cmd.get("cmd_id", ""))
        seq = cmd.get("seq")
        err = self._check_schema(cmd)
        if err:
            self._ack(cmd_id, seq if isinstance(seq, int) else 0, "rejected", reason=f"invalid command: {err}")
            return
        with self._lock:
            if cmd_id in self._seen:
                log.info("duplicate cmd %s ignored", cmd_id)
                return
            self._seen[cmd_id] = None
            while len(self._seen) > 512:
                self._seen.popitem(last=False)

            if now_ms() > int(cmd["expires_at_ms"]):
                self._ack(cmd_id, seq, "expired", reason="command arrived after expires_at_ms")
                return
            if not self.can_ok():
                self._ack(cmd_id, seq, "rejected", reason="ESP not reachable (no VDVC_Status on CAN)")
                return

            target_cmd = None
            if cmd["type"] == "cancel":
                target_cmd = cmd["target_cmd_id"]
                previous = self._history.get(target_cmd)
                if previous is None:
                    self._ack(cmd_id, seq, "rejected", reason="nothing to cancel for target_cmd_id")
                    return
                new_levels = dict(previous)
                confirmed = True  # restoring a state the driver had before
            else:
                new_levels = dict(self.request_levels)
                new_levels.update({k: int(v) for k, v in cmd["levels"].items()})
                confirmed = bool(cmd.get("confirmed", False))

            reason = self._gate(new_levels, confirmed)
            if reason:
                self._ack(cmd_id, seq, "rejected", reason=reason)
                return

            previous_levels = dict(self.status_levels or self.request_levels)
            changed = {}
            for f in specs.functions():
                if new_levels[f.id] != self.request_levels[f.id]:
                    changed[f.req_signal] = [self.request_levels[f.id], new_levels[f.id]]
            self._history[cmd_id] = previous_levels
            while len(self._history) > 64:
                self._history.popitem(last=False)

            superseded = list(self.pending.values())
            self.pending.clear()
            self.request_levels = new_levels
            self.request_seq = seq
            self.request_confirmed = confirmed
            cloud_to_ccu = max(0, now_ms() - int(cmd["issued_at_ms"]))
            self.pending[seq] = Pending(cmd_id, seq, new_levels, int(cmd["issued_at_ms"]), time.monotonic(), changed=changed, is_cancel_of=target_cmd, cloud_to_ccu_ms=cloud_to_ccu)
            log.info("cmd %s seq=%d -> CAN request %s", cmd_id, seq, changed or "(no change)")
        for old in superseded:
            self._ack(old.cmd_id, old.seq, "cancelled", reason=f"superseded by {cmd_id}")
        self._ack(cmd_id, seq, "received", latency={"cloud_to_ccu": cloud_to_ccu})

    def _check_schema(self, cmd: dict) -> str | None:
        if cmd.get("schema") != "vdvc.cmd.v1":
            return "schema must be vdvc.cmd.v1"
        if not cmd.get("cmd_id"):
            return "cmd_id missing"
        seq = cmd.get("seq")
        if not isinstance(seq, int) or not 1 <= seq <= 255:
            return "seq must be 1..255"
        for key in ("issued_at_ms", "expires_at_ms"):
            if not isinstance(cmd.get(key), int):
                return f"{key} missing"
        if cmd.get("type") == "set_levels":
            levels = cmd.get("levels")
            if not isinstance(levels, dict) or not levels:
                return "levels missing"
            valid = set(specs.function_ids())
            for k, v in levels.items():
                if k not in valid:
                    return f"unknown function {k}"
                if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 10:
                    return f"{k} must be an integer 0..10"
        elif cmd.get("type") == "cancel":
            if not cmd.get("target_cmd_id"):
                return "target_cmd_id missing"
        else:
            return "type must be set_levels or cancel"
        return None

    def _gate(self, new_levels: dict, confirmed: bool) -> str | None:
        """Deterministic safety gate. Runs on the CCU, never in the cloud or the LLM."""
        current = self.status_levels or self.request_levels
        for f in specs.functions():
            value = new_levels[f.id]
            if value < f.min_without_confirmation and value != current[f.id]:
                if not confirmed:
                    return f"{f.display_name} below {f.min_without_confirmation} needs driver confirmation"
                if f.max_speed_kph_for_off is not None and self.speed_kph > f.max_speed_kph_for_off:
                    return f"{f.display_name} off only allowed below {f.max_speed_kph_for_off:.0f} km/h (now {self.speed_kph:.0f} km/h)"
        return None

    # ================= CAN =================
    def can_ok(self) -> bool:
        return self.status_levels is not None and time.monotonic() - self.status_time < self.status_timeout

    def on_frame(self, msg: can.Message) -> None:
        if msg.is_extended_id:
            return
        if msg.arbitration_id == self.codec.veh.frame_id:
            dec = self.codec.decode(msg.arbitration_id, bytes(msg.data))
            if dec and dec.crc_ok:
                self.speed_kph = float(dec.signals["VehicleSpeed"])
            return
        if msg.arbitration_id != self.codec.sts.frame_id:
            return
        dec = self.codec.decode(msg.arbitration_id, bytes(msg.data))
        if dec is None or not dec.crc_ok:
            log.warning("VDVC_Status with bad CRC ignored")
            return
        acks = []
        with self._lock:
            sig = dec.signals
            self.status_signals = sig
            self.status_raw = bytes(msg.data)
            self.status_levels = self.codec.status_levels(sig)
            self.status_time = time.monotonic()
            if self.request_levels is None:
                # Startup: mirror what the ESP currently applies so we never overwrite it blindly.
                self.request_levels = dict(self.status_levels)
                log.info("initialised request from ESP status: %s", self.request_levels)
            applied_seq = int(sig["AppliedSeqId"])
            rejected_seq = int(sig["RejectedSeqId"])
            for seq, p in list(self.pending.items()):
                if seq == applied_seq and self.status_levels == p.levels:
                    acks.append((p, "applied", None))
                    del self.pending[seq]
                elif seq == rejected_seq and int(sig["RejectReason"]) != 0 and p.first_tx_time is not None:
                    acks.append((p, "rejected", f"ESP rejected: {REJECT_REASONS.get(int(sig['RejectReason']), 'Unknown')}"))
                    del self.pending[seq]
                    self._revert_request()
        for p, status, reason in acks:
            self._ack_pending(p, status, reason)

    def _revert_request(self) -> None:
        """After a reject/timeout, keep requesting what the ESP actually applies."""
        if self.status_levels is not None:
            self.request_levels = dict(self.status_levels)
            self.request_confirmed = False

    def build_request_frame(self) -> can.Message | None:
        with self._lock:
            if self.request_levels is None:
                return None
            self._counter = (self._counter + 1) % 16
            data = self.codec.encode_request(self.request_levels, self.request_seq, self.request_confirmed, self._counter)
            p = self.pending.get(self.request_seq)
            if p and p.first_tx_data is None:
                p.first_tx_data = data
                p.first_tx_time = time.monotonic()
        return can.Message(arbitration_id=self.codec.req.frame_id, data=data, is_extended_id=False)

    # ================= acks & state =================
    def _ack(self, cmd_id: str, seq: int, status: str, reason: str | None = None, latency: dict | None = None) -> None:
        body = {"schema": "vdvc.ack.v1", "cmd_id": cmd_id, "seq": seq or 0, "status": status, "ts_ms": now_ms()}
        if reason:
            body["reason"] = reason
        if latency:
            body["latency_ms"] = latency
        log.info("ack %s %s %s", cmd_id, status, reason or "")
        self.publish(self.topic_ack, body, 1)

    def _ack_pending(self, p: Pending, status: str, reason: str | None) -> None:
        body = {
            "schema": "vdvc.ack.v1",
            "cmd_id": p.cmd_id,
            "seq": p.seq,
            "status": status,
            "ts_ms": now_ms(),
            "can": {
                "request_id": f"0x{self.codec.req.frame_id:03X}",
                "request_name": self.codec.req.name,
                "request_data": hexdump(p.first_tx_data or b""),
                "status_id": f"0x{self.codec.sts.frame_id:03X}",
                "status_name": self.codec.sts.name,
                "status_data": hexdump(self.status_raw),
                "changed_signals": p.changed,
            },
            "latency_ms": {
                "cloud_to_ccu": p.cloud_to_ccu_ms,
                "can_round_trip": int((time.monotonic() - (p.first_tx_time or p.received_at)) * 1000),
            },
        }
        if status == "applied":
            body["applied_levels"] = dict(self.status_levels or {})
        if reason:
            body["reason"] = reason
        log.info("ack %s %s %s", p.cmd_id, status, reason or "")
        self.publish(self.topic_ack, body, 1)
        if p.is_cancel_of and status == "applied":
            self._ack(p.is_cancel_of, 0, "cancelled", reason=f"rolled back by {p.cmd_id}")

    def check_timeouts(self) -> None:
        expired = []
        with self._lock:
            for seq, p in list(self.pending.items()):
                if time.monotonic() - p.received_at > self.apply_timeout:
                    expired.append(p)
                    del self.pending[seq]
            if expired:
                self._revert_request()
        for p in expired:
            self._ack_pending(p, "timeout", "no matching VDVC_Status from ESP")

    def state_payload(self) -> dict:
        with self._lock:
            return {
                "schema": "vdvc.state.v1",
                "levels": dict(self.status_levels or {}),
                "esp_state": ESP_STATES.get(int(self.status_signals.get("EspState", -1)), "Unknown") if self.status_signals else "Unknown",
                "vehicle_speed_kph": round(self.speed_kph, 1),
                "applied_seq": int(self.status_signals.get("AppliedSeqId", 0)) if self.status_signals else 0,
                "can_ok": self.can_ok(),
                "ts_ms": now_ms(),
            }

    def maybe_publish_state(self) -> None:
        state = self.state_payload()
        key = json.dumps({k: state[k] for k in ("levels", "esp_state", "can_ok", "applied_seq")}, sort_keys=True)
        if key != self._last_state_key or time.monotonic() - self._last_state_pub >= 1.0:
            self._last_state_key = key
            self._last_state_pub = time.monotonic()
            self.publish(self.topic_state, state, 0)

    # ================= threads =================
    def _rx_loop(self) -> None:
        while not self._stop.is_set():
            msg = self.bus.recv(timeout=0.2)
            if msg is not None:
                self.on_frame(msg)

    def _tx_loop(self) -> None:
        next_t = time.monotonic()
        while not self._stop.is_set():
            frame = self.build_request_frame()
            if frame is not None:
                try:
                    self.bus.send(frame)
                except can.CanError as exc:
                    log.error("CAN send failed: %s", exc)
            next_t += self.cycle
            time.sleep(max(0.0, next_t - time.monotonic()))

    def _house_loop(self) -> None:
        while not self._stop.is_set():
            self.check_timeouts()
            try:
                self.maybe_publish_state()
            except Exception:  # noqa: BLE001 - never let publishing kill the loop
                log.exception("state publish failed")
            time.sleep(0.1)

    def start(self) -> None:
        self._threads = [threading.Thread(target=t, daemon=True, name=n) for t, n in ((self._rx_loop, "ccu-rx"), (self._tx_loop, "ccu-tx"), (self._house_loop, "ccu-house"))]
        for t in self._threads:
            t.start()

    def stop(self) -> None:
        self._stop.set()
        for t in getattr(self, "_threads", []):
            t.join(timeout=1)
