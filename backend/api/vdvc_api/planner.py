"""Turns a validated tool call into an action with absolute levels and a spoken reply."""

from __future__ import annotations

from dataclasses import dataclass, field

from . import specs


class InvalidToolCall(ValueError):
    pass


def validate_tool_call(call: dict) -> dict:
    """Strict validation of the LLM output against specs/llm/tools.json semantics."""
    if not isinstance(call, dict) or not isinstance(call.get("input", {}), dict):
        raise InvalidToolCall("tool call must be an object")
    name, args = call.get("name"), call.get("input") or {}
    valid_names = {t["name"] for t in specs.tools()}
    if name not in valid_names:
        raise InvalidToolCall(f"unknown tool {name!r}")
    if name == "adjust_vehicle_dynamics":
        changes = args.get("changes")
        if not isinstance(changes, list) or not 1 <= len(changes) <= 5:
            raise InvalidToolCall("changes must be a list of 1..5 items")
        seen = set()
        for c in changes:
            if not isinstance(c, dict) or set(c) != {"function", "mode", "value"}:
                raise InvalidToolCall("each change needs function, mode, value")
            if c["function"] not in specs.function_ids() or c["function"] in seen:
                raise InvalidToolCall(f"invalid or repeated function {c['function']!r}")
            seen.add(c["function"])
            if c["mode"] not in ("set", "increase", "decrease"):
                raise InvalidToolCall("mode must be set, increase or decrease")
            if not isinstance(c["value"], int) or isinstance(c["value"], bool) or not 0 <= c["value"] <= 10:
                raise InvalidToolCall("value must be an integer 0..10")
    elif name == "apply_preset":
        if args.get("preset") not in specs.presets():
            raise InvalidToolCall("unknown preset")
    elif name == "clarify":
        if not isinstance(args.get("question"), str):
            raise InvalidToolCall("question missing")
    return {"name": name, "input": args}


@dataclass
class Plan:
    action: str  # set_levels | confirm | cancel | query | clarify | noop
    reply: str
    levels: dict = field(default_factory=dict)  # only the functions that change, absolute values
    requires_confirmation: bool = False


def _name(fid: str) -> str:
    return specs.function(fid)["display_name"]


def plan(call: dict, current: dict) -> Plan:
    name, args = call["name"], call["input"]
    if name == "confirm_pending_action":
        return Plan("confirm", "Confirmed.")
    if name == "cancel_last_command":
        return Plan("cancel", "Cancelling the last change.")
    if name == "clarify":
        return Plan("clarify", args["question"])
    if name == "get_current_settings":
        parts = [f"{_name(f)} {current[f]}" for f in specs.function_ids()]
        return Plan("query", "Current settings: " + ", ".join(parts) + ".")

    if name == "apply_preset":
        preset = specs.presets()[args["preset"]]
        target = {fid: int(v) for fid, v in preset["levels"].items()}
        title = f"Applying the {preset['display_name'].lower()} setup"
    else:
        target = {}
        for c in args["changes"]:
            base = current[c["function"]]
            value = c["value"] if c["mode"] == "set" else base + c["value"] if c["mode"] == "increase" else base - c["value"]
            target[c["function"]] = max(0, min(10, value))
        title = None

    changes = {fid: v for fid, v in target.items() if v != current[fid]}
    if not changes:
        return Plan("noop", "That is already the current setting.")

    needs_confirm = any(v < specs.function(fid)["safety"].get("min_without_confirmation", 0) for fid, v in changes.items())
    descr = ", ".join(f"{_name(fid)} from level {current[fid]} to {v}" for fid, v in changes.items())
    if needs_confirm:
        reply = f"Switching {descr} reduces vehicle stability. Say 'confirm' to proceed."
    elif title:
        reply = f"{title}: {descr}."
    else:
        reply = f"Setting {descr}."
    return Plan("set_levels", reply, changes, needs_confirm)
