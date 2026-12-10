"""Tool-to-CAN mapper: executes the voice assistant's vehicle tools on the CAN bus.

    tool call (adjust_vehicle_dynamics, apply_preset, confirm_pending_action,
               cancel_last_command, get_current_settings)
      -> validate -> plan absolute levels (planner.py)
      -> confirmation hold for stability-reducing changes
      -> Bridge: cyclic VDVC_Request 0x3A0, safety gate, wait for VDVC_Status 0x3A1
      -> result dict (status applied | needs_confirmation | rejected | timeout | no_change | ok | error)

All methods block for at most ``wait_s`` seconds; the MCP server runs them in a worker thread.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass

import can

from . import planner, specs
from .bridge import Bridge, now_ms
from .codec import Codec

log = logging.getLogger("tool2can")

TERMINAL = {"applied", "rejected", "timeout", "expired", "cancelled"}
CONFIRM_WINDOW_S = 30.0


class AckRouter:
    """Bridge publisher: collects acks per cmd_id so a caller can wait for the terminal one."""

    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._acks: dict[str, list[dict]] = {}

    def __call__(self, topic: str, body: dict, qos: int) -> None:
        if not topic.endswith("/ack"):
            return
        with self._cv:
            lst = self._acks.setdefault(str(body.get("cmd_id", "")), [])
            lst.append(body)
            while len(self._acks) > 256:
                self._acks.pop(next(iter(self._acks)))
            self._cv.notify_all()

    def wait(self, cmd_id: str, timeout: float) -> dict | None:
        end = time.monotonic() + timeout
        with self._cv:
            while True:
                for a in self._acks.get(cmd_id, []):
                    if a.get("status") in TERMINAL:
                        return a
                left = end - time.monotonic()
                if left <= 0:
                    return None
                self._cv.wait(left)


@dataclass
class PendingConfirmation:
    plan: planner.Plan
    created: float
    description: str


class Tool2Can:
    def __init__(self, bus: can.BusABC, ccu_id: str, *, codec: Codec | None = None, cycle_ms: int = 100, apply_timeout_ms: int = 1500, wait_s: float = 3.0):
        self.ccu_id = ccu_id
        self.router = AckRouter()
        self.bridge = Bridge(bus, ccu_id, self.router, codec, cycle_ms=cycle_ms, apply_timeout_ms=apply_timeout_ms)
        self.wait_s = wait_s
        self._lock = threading.Lock()
        self._seq = 0
        self._pending: PendingConfirmation | None = None
        self._last_applied: str | None = None  # cmd_id that cancel_last_command rolls back
        self.history: list[dict] = []  # last tool calls, for the CAN UI / debugging

    # ---------------- lifecycle
    def start(self) -> None:
        self.bridge.start()

    def stop(self) -> None:
        self.bridge.stop()

    def wait_ready(self, timeout: float = 5.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.bridge.can_ok():
                return True
            time.sleep(0.05)
        return False

    # ---------------- public API (one call per tool)
    def call(self, name: str, args: dict | None = None) -> dict:
        t0 = time.monotonic()
        try:
            result = self._dispatch(name, args or {})
        except planner.InvalidToolCall as exc:
            result = {"status": "error", "message": f"Invalid request: {exc}"}
        except Exception as exc:  # noqa: BLE001 - a tool call must always get an answer
            log.exception("tool %s failed", name)
            result = {"status": "error", "message": f"Internal error: {exc.__class__.__name__}"}
        result.setdefault("latency_ms", {})["tool_total"] = int((time.monotonic() - t0) * 1000)
        self.history.append({"ts_ms": now_ms(), "name": name, "input": args or {}, "status": result["status"]})
        del self.history[:-50]
        log.info("tool %s %s -> %s", name, json.dumps(args or {}), result["status"])
        return result

    def vehicle_state(self) -> dict:
        state = self.bridge.state_payload()
        state.pop("schema", None)
        pending = self._pending_live()
        state["pending_confirmation"] = pending.description if pending else None
        state["ccu_id"] = self.ccu_id
        return state

    # ---------------- internals
    def _dispatch(self, name: str, args: dict) -> dict:
        clean = planner.validate(name, args)
        if name == "get_current_settings":
            return self._settings()
        if not self.bridge.can_ok():
            return {"status": "error", "message": "The vehicle ECU is not responding on CAN; nothing was changed."}
        if name == "confirm_pending_action":
            return self._confirm()
        if name == "cancel_last_command":
            return self._cancel()
        return self._set(name, clean)

    def _current(self) -> dict:
        with self.bridge._lock:  # noqa: SLF001 - same package
            return dict(self.bridge.status_levels or self.bridge.request_levels or specs.default_levels())

    def _settings(self) -> dict:
        if not self.bridge.can_ok():
            return {"status": "error", "message": "The vehicle ECU is not responding on CAN."}
        levels = self._current()
        return {"status": "ok", "message": "Current settings: " + planner.describe_levels(levels), "levels": levels, "vehicle_speed_kph": round(self.bridge.speed_kph, 1)}

    def _pending_live(self) -> PendingConfirmation | None:
        with self._lock:
            if self._pending and time.monotonic() - self._pending.created > CONFIRM_WINDOW_S:
                self._pending = None
            return self._pending

    def _set(self, name: str, args: dict) -> dict:
        current = self._current()
        plan = planner.plan_levels(name, args, current)
        if not plan.levels:
            with self._lock:
                self._pending = None
            return {"status": "no_change", "message": plan.message, "levels": current}
        if plan.requires_confirmation:
            with self._lock:
                self._pending = PendingConfirmation(plan, time.monotonic(), plan.message)
            return {
                "status": "needs_confirmation",
                "message": plan.message + f" Ask the driver to say 'confirm' within {int(CONFIRM_WINDOW_S)} seconds.",
                "proposed": {fid: v for fid, v in plan.levels.items()},
                "levels": current,
            }
        with self._lock:
            self._pending = None
        return self._send({"type": "set_levels", "levels": plan.levels, "confirmed": False}, plan)

    def _confirm(self) -> dict:
        pending = self._pending_live()
        if pending is None:
            return {"status": "error", "message": "There is nothing waiting for confirmation (or it expired). Ask the driver to repeat the request."}
        with self._lock:
            self._pending = None
        return self._send({"type": "set_levels", "levels": pending.plan.levels, "confirmed": True}, pending.plan)

    def _cancel(self) -> dict:
        with self._lock:
            target = self._last_applied
        if not target:
            return {"status": "error", "message": "There is no change to undo."}
        before = self._current()
        result = self._send({"type": "cancel", "target_cmd_id": target}, None)
        if result["status"] == "applied":
            after = result.get("levels", {})
            changed = {f: [before[f], after[f]] for f in after if before.get(f) != after.get(f)}
            result["changed"] = changed
            result["message"] = "Undone. " + planner.describe_levels(after)
            with self._lock:
                self._last_applied = None
        return result

    def _next_seq(self) -> int:
        with self._lock:
            self._seq = self._seq % 255 + 1
            return self._seq

    def _send(self, body: dict, plan: planner.Plan | None) -> dict:
        cmd_id = str(uuid.uuid4())
        issued = now_ms()
        cmd = {"schema": "vdvc.cmd.v1", "cmd_id": cmd_id, "seq": self._next_seq(), "issued_at_ms": issued, "expires_at_ms": issued + 5000, "ccu_id": self.ccu_id, **body}
        self.bridge.handle_command(json.dumps(cmd).encode())
        ack = self.router.wait(cmd_id, self.wait_s)
        if ack is None:
            return {"status": "timeout", "message": "The ECU did not confirm the change in time; settings are unchanged.", "levels": self._current()}
        status = ack["status"]
        out: dict = {"status": status, "levels": dict(ack.get("applied_levels") or self._current())}
        if "can" in ack:
            can_info = dict(ack["can"])
            out["can"] = {k: can_info[k] for k in ("request_id", "request_data", "status_id", "status_data") if k in can_info}
        if "latency_ms" in ack:
            out["latency_ms"] = dict(ack["latency_ms"])
        if status == "applied":
            with self._lock:
                if body["type"] == "set_levels":
                    self._last_applied = cmd_id
            if plan is not None:
                out["changed"] = plan.changed
                out["message"] = f"Done. {plan.summary}."
        else:
            reason = ack.get("reason", "")
            out["message"] = {"rejected": f"Rejected: {reason}.", "timeout": "The ECU did not confirm the change in time; settings are unchanged.", "expired": "The command expired before it reached the ECU.", "cancelled": f"Cancelled: {reason}."}.get(status, reason)
            if status in ("expired", "cancelled"):
                out["status"] = "rejected"
        return out
