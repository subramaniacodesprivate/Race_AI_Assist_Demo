import json
import time

import pytest

from vdvc_api import handler, store


class FakeStore:
    def __init__(self):
        self.items = {}
        self.seq = 0

    def next_seq(self, ccu):
        self.seq += 1
        return self.seq

    def get_state(self, ccu):
        return self.items.get(f"STATE#{ccu}")

    def put_command(self, cmd_id, owner, ccu, record):
        self.items[f"CMD#{cmd_id}"] = {"owner": owner, "ccu_id": ccu, **record}
        self.items[f"LAST#{owner}#{ccu}"] = cmd_id

    def get_command(self, cmd_id):
        return self.items.get(f"CMD#{cmd_id}"), self.items.get(f"ACK#{cmd_id}")

    def last_command(self, owner, ccu):
        return self.items.get(f"LAST#{owner}#{ccu}")

    def put_pending(self, owner, record, seconds=20):
        self.items[f"PENDING#{owner}"] = {**record, "expires_at": time.time() + seconds}

    def pop_pending(self, owner):
        return self.items.pop(f"PENDING#{owner}", None)


class FakeIot:
    def __init__(self):
        self.published = []

    def publish(self, topic, qos, payload):
        self.published.append((topic, qos, json.loads(payload)))


@pytest.fixture
def env(monkeypatch):
    fs, fi = FakeStore(), FakeIot()
    for name in ("next_seq", "get_state", "put_command", "get_command", "last_command", "put_pending", "pop_pending"):
        monkeypatch.setattr(store, name, getattr(fs, name))
    monkeypatch.setattr(handler, "iot", lambda: fi)
    monkeypatch.setenv("ALLOWED_CCU_IDS", "ccu-sim-01")
    monkeypatch.setenv("INTERPRETER", "rules")
    return fs, fi


def call(route, body=None, path=None, sub="user-1"):
    ev = {"routeKey": route, "requestContext": {"authorizer": {"jwt": {"claims": {"sub": sub}}}}, "pathParameters": path or {}}
    if body is not None:
        ev["body"] = json.dumps(body)
    r = handler.lambda_handler(ev, None)
    return r["statusCode"], json.loads(r["body"])


def say(text):
    return call("POST /v1/voice-commands", {"ccuId": "ccu-sim-01", "transcript": text})


def test_set_publishes_mqtt(env):
    fs, fi = env
    code, out = say("Set traction control to level six")
    assert code == 200 and out["status"] == "sent"
    topic, qos, payload = fi.published[0]
    assert topic == "vdvc/v1/ccu-sim-01/cmd" and qos == 1
    assert payload["levels"] == {"traction_control": 6} and payload["seq"] == 1 and payload["confirmed"] is False
    assert payload["expires_at_ms"] - payload["issued_at_ms"] == 10000


def test_esp_off_confirmation_flow(env):
    fs, fi = env
    code, out = say("Turn ESP stabilization off")
    assert out["status"] == "awaiting_confirmation" and not fi.published
    code, out = say("confirm")
    assert out["status"] == "sent"
    assert fi.published[0][2]["levels"] == {"esp_stabilization": 0} and fi.published[0][2]["confirmed"] is True


def test_cancel_and_ownership(env):
    fs, fi = env
    _, out = say("set traction control to 8")
    cmd_id = out["cmdId"]
    assert call("GET /v1/commands/{cmdId}", path={"cmdId": cmd_id}, sub="someone-else")[0] == 404
    assert call("GET /v1/commands/{cmdId}", path={"cmdId": cmd_id})[0] == 200
    _, out = say("undo that")
    assert out["status"] == "sent" and fi.published[-1][2]["type"] == "cancel" and fi.published[-1][2]["target_cmd_id"] == cmd_id


def test_rejects_unknown_ccu_and_bad_input(env):
    assert call("POST /v1/voice-commands", {"ccuId": "other-car", "transcript": "x"})[0] == 403
    assert call("POST /v1/voice-commands", {"ccuId": "ccu-sim-01", "transcript": ""})[0] == 400
    assert call("POST /v1/voice-commands", {"ccuId": "ccu-sim-01", "transcript": "x" * 301})[0] == 400
    ev = {"routeKey": "POST /v1/voice-commands", "requestContext": {}, "body": "{}"}
    assert handler.lambda_handler(ev, None)["statusCode"] == 401


def test_state(env):
    fs, _ = env
    fs.items["STATE#ccu-sim-01"] = {"levels": {"traction_control": 9}, "received_ms": time.time() * 1000}
    code, out = call("GET /v1/vehicles/{ccuId}/state", path={"ccuId": "ccu-sim-01"})
    assert code == 200 and out["online"] and out["levels"]["traction_control"] == 9
