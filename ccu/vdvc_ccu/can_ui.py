"""CAN trace UI for the demo, served on the Graviton instance.

Default: binds to 127.0.0.1 only. Reach it through an SSM Session Manager port-forward:
    aws ssm start-session --target <instance-id> \
      --document-name AWS-StartPortForwardingSession \
      --parameters '{"portNumber":["8080"],"localPortNumber":["8080"]}'
then open http://localhost:8080

Optional direct access (`make can-ui-allow IP=<your ip>`): binds to 0.0.0.0, the security
group allows port 8080 only from that IP, and every request needs HTTP basic auth
(user "vdvc", password generated on the instance; `make can-ui-password` shows it).
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
import os
import secrets
import threading
import time
from collections import deque
from pathlib import Path

import can
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from . import specs
from .canbus import make_bus
from .codec import ESP_STATES, REJECT_REASONS, Codec, hexdump

log = logging.getLogger("can-ui")

_IGNORE = {"ReqAliveCtr", "ReqCRC", "StsAliveCtr", "StsCRC", "VehStAliveCtr", "VehStCRC"}
_SENDER = {"VDVC_Request": "CCU → ESP", "VDVC_Status": "ESP → CCU", "ESP_VehicleState": "ESP → CCU"}


class TraceModel:
    def __init__(self, codec: Codec):
        self.codec = codec
        self.lock = threading.Lock()
        self.table: dict[int, dict] = {}
        self.events: deque = deque(maxlen=300)
        self._event_id = 0
        self._prev: dict[int, dict] = {}
        self._req_seq_time: dict[int, float] = {}
        self.started = time.time()

    def _add_event(self, **ev) -> None:
        self._event_id += 1
        ev["id"] = self._event_id
        ev["ts"] = time.time()
        self.events.append(ev)

    def on_frame(self, msg: can.Message) -> None:
        data = bytes(msg.data)
        dec = self.codec.decode(msg.arbitration_id, data)
        ts = time.time()
        with self.lock:
            row = self.table.get(msg.arbitration_id)
            if row is None:
                row = self.table[msg.arbitration_id] = {"id": f"0x{msg.arbitration_id:03X}", "count": 0, "cycle_ms": None, "last_ts": None}
            if row["last_ts"] is not None:
                dt = (ts - row["last_ts"]) * 1000
                row["cycle_ms"] = dt if row["cycle_ms"] is None else 0.9 * row["cycle_ms"] + 0.1 * dt
            row.update(count=row["count"] + 1, last_ts=ts, data=hexdump(data), dlc=len(data))
            if dec is None:
                row.update(name="(unknown)", direction="?", signals={}, crc_ok=None)
                return
            signals = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in dec.signals.items()}
            row.update(name=dec.name, direction=_SENDER.get(dec.name, ""), signals=signals, crc_ok=dec.crc_ok)
            prev = self._prev.get(msg.arbitration_id)
            self._prev[msg.arbitration_id] = signals
            if prev is None:
                self._add_event(kind="first", frame=row["id"], name=dec.name, data=row["data"], text=f"{dec.name} seen on bus")
                return
            changed = {k: [prev[k], v] for k, v in signals.items() if k not in _IGNORE and prev.get(k) != v}
            if not changed:
                return
            if dec.name == "VDVC_Request":
                seq = signals["ReqSeqId"]
                self._req_seq_time[seq] = ts
                self._add_event(kind="request", frame=row["id"], name=dec.name, data=row["data"], changed=changed, seq=seq, text=f"CCU requests seq {seq}")
            elif dec.name == "VDVC_Status":
                applied = signals["AppliedSeqId"]
                latency = None
                if "AppliedSeqId" in changed and applied in self._req_seq_time:
                    latency = int((ts - self._req_seq_time[applied]) * 1000)
                reason = REJECT_REASONS.get(int(signals["RejectReason"]), "?")
                if "RejectedSeqId" in changed or "RejectReason" in changed:
                    if signals["RejectReason"]:
                        self._add_event(kind="reject", frame=row["id"], name=dec.name, data=row["data"], changed=changed, seq=signals["RejectedSeqId"], text=f"ESP rejected seq {signals['RejectedSeqId']}: {reason}")
                        return
                self._add_event(kind="status", frame=row["id"], name=dec.name, data=row["data"], changed=changed, seq=applied, latency_ms=latency, text=f"ESP applied seq {applied}" if "AppliedSeqId" in changed else "ESP status changed")
            elif dec.name == "ESP_VehicleState":
                if abs(changed.get("VehicleSpeed", [0, 0])[1] - changed.get("VehicleSpeed", [0, 0])[0]) >= 1:
                    self._add_event(kind="vehicle", frame=row["id"], name=dec.name, data=row["data"], changed={"VehicleSpeed": changed["VehicleSpeed"]}, text="Vehicle speed changed")

    def snapshot(self, after: int) -> dict:
        now = time.time()
        with self.lock:
            rows = []
            for fid in sorted(self.table):
                r = dict(self.table[fid])
                r["age_ms"] = int((now - r["last_ts"]) * 1000) if r["last_ts"] else None
                r["cycle_ms"] = round(r["cycle_ms"]) if r["cycle_ms"] else None
                r.pop("last_ts", None)
                rows.append(r)
            sts = self._prev.get(self.codec.sts.frame_id)
            veh = self._prev.get(self.codec.veh.frame_id)
            esp = None
            if sts:
                age = now - self.table[self.codec.sts.frame_id]["last_ts"]
                esp = {
                    "levels": [{"id": f.id, "name": f.display_name, "value": sts[f.sts_signal]} for f in specs.functions()],
                    "state": ESP_STATES.get(int(sts["EspState"]), "?") if age < 0.5 else "No signal",
                    "applied_seq": sts["AppliedSeqId"],
                    "reject_reason": REJECT_REASONS.get(int(sts["RejectReason"]), "?"),
                    "rejected_seq": sts["RejectedSeqId"],
                    "speed_kph": veh["VehicleSpeed"] if veh else None,
                }
            events = [e for e in self.events if e["id"] > after]
        return {"rows": rows, "esp": esp, "events": events, "byte_maps": self.byte_maps, "server_time": now}

    @property
    def byte_maps(self) -> dict:
        if not hasattr(self, "_byte_maps"):
            self._byte_maps = {f"0x{m.frame_id:03X}": self.codec.byte_map(m.frame_id) for m in (self.codec.req, self.codec.sts, self.codec.veh)}
        return self._byte_maps


class SimRequest(BaseModel):
    speed_kph: float = Field(ge=0, le=300)


def _authorized(header: str | None, password: str) -> bool:
    if not header or not header.startswith("Basic "):
        return False
    try:
        user, _, given = base64.b64decode(header[6:]).decode("utf-8").partition(":")
    except (binascii.Error, UnicodeDecodeError):
        return False
    return secrets.compare_digest(user.encode(), b"vdvc") & secrets.compare_digest(given.encode(), password.encode())


def create_app(model: TraceModel, sim_file: Path, password: str | None = None) -> FastAPI:
    app = FastAPI(title="VDVC CAN UI", docs_url=None, redoc_url=None, openapi_url=None)

    if password:
        @app.middleware("http")
        async def basic_auth(request, call_next):
            if not _authorized(request.headers.get("authorization"), password):
                return Response(status_code=401, headers={"WWW-Authenticate": 'Basic realm="VDVC CAN UI", charset="UTF-8"', "Cache-Control": "no-store"})
            return await call_next(request)
    static = Path(__file__).parent / "static"
    sec_headers = {
        "Cache-Control": "no-store",
        "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
        "X-Content-Type-Options": "nosniff",
        "Referrer-Policy": "no-referrer",
    }

    @app.get("/")
    def root():
        return FileResponse(static / "can_ui.html", media_type="text/html", headers=sec_headers)

    @app.get("/can_ui.js")
    def js():
        return FileResponse(static / "can_ui.js", media_type="text/javascript", headers=sec_headers)

    @app.get("/can_ui.css")
    def css():
        return FileResponse(static / "can_ui.css", media_type="text/css", headers=sec_headers)

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    @app.get("/api/snapshot")
    def snapshot(after: int = 0):
        return model.snapshot(after)

    @app.get("/api/sim")
    def get_sim():
        try:
            return json.loads(sim_file.read_text())
        except (OSError, ValueError):
            return {"speed_kph": 0}

    @app.post("/api/sim")
    def set_sim(req: SimRequest):
        try:
            sim_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = sim_file.with_suffix(".tmp")
            tmp.write_text(json.dumps({"speed_kph": req.speed_kph}))
            tmp.replace(sim_file)
        except OSError as exc:
            raise HTTPException(500, f"cannot write sim file: {exc}") from exc
        return {"speed_kph": req.speed_kph}

    return app


def start_listener(model: TraceModel, bus: can.BusABC) -> threading.Thread:
    def loop():
        while True:
            msg = bus.recv(timeout=1.0)
            if msg is not None:
                model.on_frame(msg)

    t = threading.Thread(target=loop, daemon=True, name="can-ui-rx")
    t.start()
    return t


def main() -> None:
    import uvicorn

    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(name)s %(levelname)s %(message)s")
    model = TraceModel(Codec())
    start_listener(model, make_bus())
    password = os.environ.get("CAN_UI_PASSWORD") or None
    host = os.environ.get("CAN_UI_HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "::1", "localhost") and not password:
        raise SystemExit("refusing to listen on a non-loopback address without CAN_UI_PASSWORD")
    app = create_app(model, Path(os.environ.get("VDVC_SIM_FILE", "/var/lib/vdvc/sim.json")), password)
    uvicorn.run(app, host=host, port=int(os.environ.get("CAN_UI_PORT", "8080")), log_level="warning", server_header=False)


if __name__ == "__main__":
    main()
