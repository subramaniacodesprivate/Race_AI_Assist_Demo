"""CAN encoding/decoding for the VDVC network, driven by specs/can/vdvc.dbc.

E2E protection (demo only, AUTOSAR-Profile-1-like):
  * 4-bit alive counter in byte 6 (bits 48..51)
  * CRC-8 SAE J1850 (poly 0x1D, init 0xFF, xorout 0xFF) in byte 7,
    computed over the Data ID (= frame id, low byte then high byte) + bytes 0..6.
"""

from __future__ import annotations

from dataclasses import dataclass

import cantools

from . import specs

REQUEST = "VDVC_Request"
STATUS = "VDVC_Status"
VEHICLE_STATE = "ESP_VehicleState"

ESP_STATES = {0: "Init", 1: "Active", 2: "Degraded", 3: "Fault"}
REJECT_REASONS = {
    0: "None",
    1: "OutOfRange",
    2: "CrcError",
    3: "AliveCounterError",
    4: "NotConfirmed",
    5: "VehicleStateNotAllowed",
}

_CRC_FIELDS = {REQUEST: ("ReqAliveCtr", "ReqCRC"), STATUS: ("StsAliveCtr", "StsCRC"), VEHICLE_STATE: ("VehStAliveCtr", "VehStCRC")}


def crc8_j1850(data: bytes) -> int:
    crc = 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1D) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc ^ 0xFF


def e2e_crc(frame_id: int, payload7: bytes) -> int:
    return crc8_j1850(bytes([frame_id & 0xFF, (frame_id >> 8) & 0xFF]) + bytes(payload7[:7]))


def hexdump(data: bytes) -> str:
    return " ".join(f"{b:02X}" for b in data)


@dataclass
class Decoded:
    name: str
    frame_id: int
    signals: dict
    crc_ok: bool


class Codec:
    def __init__(self, dbc_file=None):
        self.db = cantools.database.load_file(str(dbc_file or specs.dbc_path()))
        self.req = self.db.get_message_by_name(REQUEST)
        self.sts = self.db.get_message_by_name(STATUS)
        self.veh = self.db.get_message_by_name(VEHICLE_STATE)
        self.funcs = specs.functions()

    # ---------- generic ----------
    def _encode(self, msg, values: dict, counter: int) -> bytes:
        alive, crc = _CRC_FIELDS[msg.name]
        vals = dict(values)
        vals[alive] = counter & 0x0F
        vals[crc] = 0
        data = bytearray(msg.encode(vals, strict=True))
        data[7] = e2e_crc(msg.frame_id, data)
        return bytes(data)

    def decode(self, frame_id: int, data: bytes) -> Decoded | None:
        try:
            msg = self.db.get_message_by_frame_id(frame_id)
        except KeyError:
            return None
        signals = msg.decode(bytes(data), decode_choices=False, scaling=True)
        crc_ok = len(data) == 8 and e2e_crc(frame_id, data) == data[7]
        return Decoded(msg.name, frame_id, signals, crc_ok)

    # ---------- request ----------
    def encode_request(self, levels: dict, seq: int, confirmed: bool, counter: int) -> bytes:
        values = {f.req_signal: int(levels[f.id]) for f in self.funcs}
        values["EspOffConfirmed"] = 1 if confirmed else 0
        values["ReqSeqId"] = seq & 0xFF
        return self._encode(self.req, values, counter)

    def request_levels(self, signals: dict) -> dict:
        return {f.id: int(signals[f.req_signal]) for f in self.funcs}

    # ---------- status ----------
    def encode_status(self, levels: dict, applied_seq: int, esp_state: int, reject_reason: int, rejected_seq: int, counter: int) -> bytes:
        values = {f.sts_signal: int(levels[f.id]) for f in self.funcs}
        values.update(AppliedSeqId=applied_seq & 0xFF, EspState=esp_state, RejectReason=reject_reason, RejectedSeqId=rejected_seq & 0xFF)
        return self._encode(self.sts, values, counter)

    def status_levels(self, signals: dict) -> dict:
        return {f.id: int(signals[f.sts_signal]) for f in self.funcs}

    # ---------- vehicle state ----------
    def encode_vehicle_state(self, speed_kph: float, yaw_rate: float, counter: int) -> bytes:
        return self._encode(self.veh, {"VehicleSpeed": round(speed_kph, 2), "YawRate": round(yaw_rate, 2)}, counter)

    # ---------- helpers for the UI ----------
    def byte_map(self, frame_id: int) -> list[list[str]]:
        """For each of the 8 bytes, the signal names that occupy bits in it."""
        msg = self.db.get_message_by_frame_id(frame_id)
        out: list[list[str]] = [[] for _ in range(msg.length)]
        for s in msg.signals:
            for bit in range(s.start, s.start + s.length):  # little endian signals only in this DBC
                name = s.name
                if name not in out[bit // 8]:
                    out[bit // 8].append(name)
        return out
