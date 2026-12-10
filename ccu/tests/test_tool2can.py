"""tool2can: the five demo voice commands as tool calls, end to end over virtual CAN."""

import pytest

from rig import tool2can_rig

DEFAULTS = {"balance": 5, "brake_balance": 6, "steering_response": 7, "traction_control": 4, "esp_stabilization": 2}


@pytest.fixture
def rig():
    with tool2can_rig() as r:
        yield r


def adjust(t2c, fid, mode, value):
    return t2c.call("adjust_vehicle_dynamics", {"changes": [{"function": fid, "mode": mode, "value": value}]})


def test_demo_commands(rig):
    esp, t2c = rig
    r = t2c.call("get_current_settings", {})
    assert r["status"] == "ok" and r["levels"] == DEFAULTS

    r = adjust(t2c, "traction_control", "set", 6)  # "set traction control to six"
    assert r["status"] == "applied" and r["levels"]["traction_control"] == 6
    assert r["changed"] == {"traction_control": [4, 6]} and r["can"]["request_id"] == "0x3A0"
    assert r["message"].startswith("Done. Traction Control from level 4 to 6")

    r = adjust(t2c, "brake_balance", "increase", 2)  # relative change resolved on the CCU
    assert r["status"] == "applied" and r["levels"]["brake_balance"] == 8

    r = t2c.call("apply_preset", {"preset": "wet_track"})
    assert r["status"] == "applied"
    assert r["levels"] == {"balance": 4, "brake_balance": 5, "steering_response": 6, "traction_control": 8, "esp_stabilization": 6}
    assert esp.levels == r["levels"]


def test_esp_off_needs_confirmation_then_confirm(rig):
    esp, t2c = rig
    r = adjust(t2c, "esp_stabilization", "set", 0)
    assert r["status"] == "needs_confirmation" and "confirm" in r["message"]
    assert esp.levels["esp_stabilization"] == 2  # nothing sent yet
    assert t2c.vehicle_state()["pending_confirmation"]
    r = t2c.call("confirm_pending_action", {})
    assert r["status"] == "applied" and r["levels"]["esp_stabilization"] == 0
    assert t2c.call("confirm_pending_action", {})["status"] == "error"  # nothing pending any more


def test_esp_off_rejected_at_speed(rig, tmp_path):
    esp, t2c = rig
    esp.speed_kph = 90.0
    import time

    time.sleep(0.15)  # bridge sees ESP_VehicleState
    adjust(t2c, "esp_stabilization", "set", 0)
    r = t2c.call("confirm_pending_action", {})
    assert r["status"] == "rejected" and "km/h" in r["message"]
    assert esp.levels["esp_stabilization"] == 2


def test_cancel_last_command(rig):
    esp, t2c = rig
    adjust(t2c, "steering_response", "increase", 1)
    assert esp.levels["steering_response"] == 8
    r = t2c.call("cancel_last_command", {})
    assert r["status"] == "applied" and r["levels"]["steering_response"] == 7
    assert r["changed"] == {"steering_response": [8, 7]}
    assert t2c.call("cancel_last_command", {})["status"] == "error"


def test_no_change_and_invalid(rig):
    _, t2c = rig
    assert adjust(t2c, "balance", "set", 5)["status"] == "no_change"
    assert adjust(t2c, "balance", "decrease", 9)["levels"]["balance"] == 0  # clamped
    assert adjust(t2c, "wings", "set", 3)["status"] == "error"
    assert t2c.call("apply_preset", {"preset": "moon"})["status"] == "error"
    assert t2c.call("consult_reasoner", {"question": "x"})["status"] == "error"  # cloud tool, not on the CCU


def test_ecu_offline():
    with tool2can_rig() as (esp, t2c):
        esp.stop()
        import time

        time.sleep(0.7)
        r = adjust(t2c, "balance", "set", 3)
        assert r["status"] == "error" and "not responding" in r["message"]
