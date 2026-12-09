import pytest

from vdvc_api import planner, rules

START = {"balance": 5, "brake_balance": 6, "steering_response": 7, "traction_control": 4, "esp_stabilization": 2}


def run(text, current=START):
    call = planner.validate_tool_call(rules.interpret(text))
    return call, planner.plan(call, current)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Set traction control to level six", {"traction_control": 6}),
        ("set traction to 6", {"traction_control": 6}),
        ("Increase brake balance by two", {"brake_balance": 8}),
        ("The car is understeering into corners, give me a sharper steering response", {"steering_response": 8}),
        ("Activate the wet track setup", {"balance": 4, "brake_balance": 5, "steering_response": 6, "traction_control": 8, "esp_stabilization": 6}),
        ("Lower traction control a bit", {"traction_control": 3}),
        ("Traktion auf fünf", {"traction_control": 5}),
    ],
)
def test_demo_phrases(text, expected):
    _, p = run(text)
    assert p.action == "set_levels" and p.levels == expected and not p.requires_confirmation


def test_esp_off_needs_confirmation():
    call, p = run("Switch ESP stabilization off")
    assert call["input"]["changes"] == [{"function": "esp_stabilization", "mode": "set", "value": 0}]
    assert p.requires_confirmation and "confirm" in p.reply.lower()


def test_confirm_cancel_query_clarify():
    assert run("Confirm")[1].action == "confirm"
    assert run("cancel that")[1].action == "cancel"
    assert run("What are the current settings?")[1].action == "query"
    assert run("play some music")[1].action == "clarify"


def test_clamping_and_noop():
    _, p = run("increase traction control by 9")
    assert p.levels == {"traction_control": 10}
    _, p = run("set traction control to 4")
    assert p.action == "noop"


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "rm_rf", "input": {}},
        {"name": "adjust_vehicle_dynamics", "input": {"changes": [{"function": "traction_control", "mode": "set", "value": 11}]}},
        {"name": "adjust_vehicle_dynamics", "input": {"changes": [{"function": "can_raw", "mode": "set", "value": 1}]}},
        {"name": "adjust_vehicle_dynamics", "input": {"changes": [{"function": "balance", "mode": "set", "value": True}]}},
        {"name": "apply_preset", "input": {"preset": "drift_mode"}},
    ],
)
def test_llm_output_is_validated(bad):
    with pytest.raises(planner.InvalidToolCall):
        planner.validate_tool_call(bad)
