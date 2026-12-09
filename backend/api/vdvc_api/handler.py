"""HTTP API (API Gateway HTTP API, JWT authorizer = Cognito user pool) for the VDVC demo.

Routes:
  POST /v1/voice-commands             {ccuId, transcript}  -> interpret, plan, publish MQTT
  GET  /v1/commands/{cmdId}           command + latest ack (frontend polls this)
  POST /v1/commands/{cmdId}/cancel    roll back a command
  GET  /v1/vehicles/{ccuId}/state     latest ESP-reported levels + online flag
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid

import boto3

from . import llm, planner, specs, store

log = logging.getLogger()
log.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

_iot = None
CCU_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
UUID_RE = re.compile(r"^[0-9a-f-]{36}$")
COMMAND_TTL_MS = int(os.environ.get("COMMAND_TTL_MS", "10000"))


def iot():
    """IoT data-plane client for the account's ATS endpoint (looked up once per container)."""
    global _iot
    if _iot is None:
        endpoint = os.environ.get("IOT_DATA_ENDPOINT") or boto3.client("iot").describe_endpoint(endpointType="iot:Data-ATS")["endpointAddress"]
        _iot = boto3.client("iot-data", endpoint_url=f"https://{endpoint}")
    return _iot


def resp(status: int, body: dict) -> dict:
    return {"statusCode": status, "headers": {"Content-Type": "application/json", "Cache-Control": "no-store"}, "body": json.dumps(body, default=str)}


def allowed_ccus() -> set[str]:
    return {c.strip() for c in os.environ.get("ALLOWED_CCU_IDS", "").split(",") if c.strip()}


def current_levels(ccu_id: str) -> tuple[dict, dict | None]:
    state = store.get_state(ccu_id)
    levels = specs.default_levels()
    if state and isinstance(state.get("levels"), dict) and state["levels"]:
        levels.update({k: int(v) for k, v in state["levels"].items() if k in levels})
    return levels, state


def publish_command(ccu_id: str, body: dict) -> str:
    topic = f"vdvc/v1/{ccu_id}/cmd"
    iot().publish(topic=topic, qos=1, payload=json.dumps(body, separators=(",", ":")).encode())
    return topic


def build_set_levels(ccu_id: str, levels: dict, previous: dict, confirmed: bool, utterance: str, source: str) -> dict:
    now = int(time.time() * 1000)
    return {
        "schema": "vdvc.cmd.v1",
        "cmd_id": str(uuid.uuid4()),
        "seq": store.next_seq(ccu_id),
        "type": "set_levels",
        "issued_at_ms": now,
        "expires_at_ms": now + COMMAND_TTL_MS,
        "levels": levels,
        "previous_levels": previous,
        "confirmed": confirmed,
        "source": source,
        "utterance": utterance[:300],
    }


def build_cancel(ccu_id: str, target: str) -> dict:
    now = int(time.time() * 1000)
    return {"schema": "vdvc.cmd.v1", "cmd_id": str(uuid.uuid4()), "seq": store.next_seq(ccu_id), "type": "cancel", "issued_at_ms": now, "expires_at_ms": now + COMMAND_TTL_MS, "target_cmd_id": target, "source": "cloud-api"}


def send(owner: str, ccu_id: str, body: dict, extra: dict) -> dict:
    topic = publish_command(ccu_id, body)
    store.put_command(body["cmd_id"], owner, ccu_id, {"payload": body, "topic": topic, "created_ms": body["issued_at_ms"], **extra})
    return {"cmdId": body["cmd_id"], "mqtt": {"topic": topic, "qos": 1, "payload": body}}


def voice_command(owner: str, payload: dict) -> dict:
    ccu_id = str(payload.get("ccuId", ""))
    transcript = re.sub(r"[\x00-\x1f\x7f]", " ", str(payload.get("transcript", ""))).strip()
    if not CCU_RE.match(ccu_id) or ccu_id not in allowed_ccus():
        return resp(403, {"error": "unknown ccuId"})
    if not 1 <= len(transcript) <= 300:
        return resp(400, {"error": "transcript must be 1..300 characters"})

    levels, _ = current_levels(ccu_id)
    t0 = time.time()
    raw_call, interpreter = llm.interpret(transcript, levels)
    llm_ms = int((time.time() - t0) * 1000)
    try:
        call = planner.validate_tool_call(raw_call)
    except planner.InvalidToolCall as exc:
        log.warning("invalid tool call %s: %s", raw_call, exc)
        call = {"name": "clarify", "input": {"question": "Sorry, I did not get that. Which setting should I change?"}}
    plan = planner.plan(call, levels)
    out = {"transcript": transcript, "interpreter": interpreter, "llm_ms": llm_ms, "toolCall": call, "currentLevels": levels, "action": plan.action, "reply": plan.reply}
    log.info(json.dumps({"event": "voice_command", "ccu": ccu_id, "interpreter": interpreter, "tool": call["name"], "action": plan.action}))

    if plan.action == "set_levels" and plan.requires_confirmation:
        store.put_pending(owner, {"ccu_id": ccu_id, "levels": plan.levels, "previous": levels, "utterance": transcript, "interpreter": interpreter})
        out["status"] = "awaiting_confirmation"
        return resp(200, out)

    if plan.action == "set_levels":
        body = build_set_levels(ccu_id, plan.levels, levels, False, transcript, "cloud-llm" if interpreter.startswith("bedrock") else "cloud-rules")
        out.update(send(owner, ccu_id, body, {"interpreter": interpreter, "tool_call": call, "reply": plan.reply}))
        out["status"] = "sent"
        return resp(200, out)

    if plan.action == "confirm":
        pending = store.pop_pending(owner)
        if not pending or pending["ccu_id"] != ccu_id:
            out.update(status="nothing_to_confirm", reply="There is nothing waiting for confirmation.")
            return resp(200, out)
        body = build_set_levels(ccu_id, pending["levels"], levels, True, pending["utterance"], "cloud-llm" if pending["interpreter"].startswith("bedrock") else "cloud-rules")
        out.update(send(owner, ccu_id, body, {"interpreter": pending["interpreter"], "tool_call": call, "reply": "Confirmed."}))
        descr = ", ".join(f"{specs.function(k)['display_name']} to {v}" for k, v in pending["levels"].items())
        out.update(status="sent", reply=f"Confirmed. Setting {descr}.")
        return resp(200, out)

    if plan.action == "cancel":
        target = store.last_command(owner, ccu_id)
        if not target:
            out.update(status="nothing_to_cancel", reply="There is no recent change to cancel.")
            return resp(200, out)
        out.update(send(owner, ccu_id, build_cancel(ccu_id, target), {"interpreter": interpreter, "tool_call": call, "reply": plan.reply}))
        out.update(status="sent", targetCmdId=target)
        return resp(200, out)

    out["status"] = "answered"
    return resp(200, out)


def get_command(owner: str, cmd_id: str) -> dict:
    if not UUID_RE.match(cmd_id):
        return resp(400, {"error": "invalid cmdId"})
    cmd, ack = store.get_command(cmd_id)
    if not cmd or cmd.get("owner") != owner:
        return resp(404, {"error": "not found"})
    return resp(200, {"cmdId": cmd_id, "ccuId": cmd["ccu_id"], "createdMs": cmd.get("created_ms"), "ack": ack})


def cancel_command(owner: str, cmd_id: str) -> dict:
    if not UUID_RE.match(cmd_id):
        return resp(400, {"error": "invalid cmdId"})
    cmd, _ = store.get_command(cmd_id)
    if not cmd or cmd.get("owner") != owner:
        return resp(404, {"error": "not found"})
    out = send(owner, cmd["ccu_id"], build_cancel(cmd["ccu_id"], cmd_id), {"interpreter": "ui-button", "reply": "Cancelled."})
    return resp(200, {"status": "sent", **out})


def vehicle_state(ccu_id: str) -> dict:
    if not CCU_RE.match(ccu_id) or ccu_id not in allowed_ccus():
        return resp(403, {"error": "unknown ccuId"})
    levels, state = current_levels(ccu_id)
    received = (state or {}).get("received_ms", 0)
    online = bool(state) and time.time() * 1000 - received < 5000
    return resp(200, {"ccuId": ccu_id, "online": online, "levels": levels, "state": state, "functions": [{"id": f["id"], "name": f["display_name"]} for f in specs.functions()]})


def lambda_handler(event, context):
    route = event.get("routeKey", "")
    claims = event.get("requestContext", {}).get("authorizer", {}).get("jwt", {}).get("claims", {})
    owner = claims.get("sub")
    if not owner:
        return resp(401, {"error": "unauthorized"})
    params = event.get("pathParameters") or {}
    try:
        if route == "POST /v1/voice-commands":
            try:
                payload = json.loads(event.get("body") or "{}")
            except ValueError:
                return resp(400, {"error": "invalid JSON"})
            return voice_command(owner, payload if isinstance(payload, dict) else {})
        if route == "GET /v1/commands/{cmdId}":
            return get_command(owner, params.get("cmdId", ""))
        if route == "POST /v1/commands/{cmdId}/cancel":
            return cancel_command(owner, params.get("cmdId", ""))
        if route == "GET /v1/vehicles/{ccuId}/state":
            return vehicle_state(params.get("ccuId", ""))
        return resp(404, {"error": "no route"})
    except Exception:  # noqa: BLE001
        log.exception("unhandled error on %s", route)
        return resp(500, {"error": "internal error"})
