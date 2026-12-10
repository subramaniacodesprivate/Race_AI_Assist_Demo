"""Turns a validated tool call into absolute target levels and a short spoken message.

Moved from the v1 API Lambda to the CCU: the tool-to-CAN mapping now lives next to the CAN bus
(tool2can-MCP), and the cloud only forwards tool calls.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import specs


class InvalidToolCall(ValueError):
    pass


def validate(name: str, args: dict) -> dict:
    """Strict validation against specs/llm/tools.json semantics. Returns the cleaned arguments."""
    if name not in specs.ccu_tool_names():
        raise InvalidToolCall(f"unknown tool {name!r}")
    if not isinstance(args, dict):
        raise InvalidToolCall("arguments must be an object")
    if name == "adjust_vehicle_dynamics":
        changes = args.get("changes")
        if not isinstance(changes, list) or not 1 <= len(changes) <= 5:
            raise InvalidToolCall("changes must be a list of 1..5 items")
        seen: set[str] = set()
        clean = []
        for c in changes:
            if not isinstance(c, dict) or not {"function", "mode", "value"} <= set(c):
                raise InvalidToolCall("each change needs function, mode, value")
            fid, mode, value = c["function"], c["mode"], c["value"]
            if fid not in specs.function_ids() or fid in seen:
                raise InvalidToolCall(f"invalid or repeated function {fid!r}")
            seen.add(fid)
            if mode not in ("set", "increase", "decrease"):
                raise InvalidToolCall("mode must be set, increase or decrease")
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 10:
                raise InvalidToolCall("value must be an integer 0..10")
            clean.append({"function": fid, "mode": mode, "value": value})
        return {"changes": clean}
    if name == "apply_preset":
        if args.get("preset") not in specs.presets():
            raise InvalidToolCall(f"unknown preset, use one of {sorted(specs.presets())}")
        return {"preset": args["preset"]}
    return {}


@dataclass
class Plan:
    levels: dict  # only the functions that change, absolute values
    message: str
    requires_confirmation: bool = False
    changed: dict = field(default_factory=dict)  # fid -> [old, new]
    summary: str = ""  # e.g. "Traction control from level 4 to 6"


def _name(fid: str) -> str:
    return specs.function_by_id(fid).display_name


def plan_levels(name: str, args: dict, current: dict) -> Plan:
    """For adjust_vehicle_dynamics / apply_preset. Relative changes are resolved here, never by the model."""
    if name == "apply_preset":
        preset = specs.presets()[args["preset"]]
        target = {fid: int(v) for fid, v in preset["levels"].items()}
        title = f"{preset['display_name']} setup"
    else:
        target = {}
        for c in args["changes"]:
            base = current[c["function"]]
            value = c["value"] if c["mode"] == "set" else base + c["value"] if c["mode"] == "increase" else base - c["value"]
            target[c["function"]] = max(0, min(10, value))
        title = None

    changes = {fid: v for fid, v in target.items() if v != current[fid]}
    changed = {fid: [current[fid], v] for fid, v in changes.items()}
    if not changes:
        return Plan({}, "That is already the current setting.")
    needs_confirm = any(v < specs.function_by_id(fid).min_without_confirmation for fid, v in changes.items())
    descr = ", ".join(f"{_name(fid)} from level {current[fid]} to {v}" for fid, v in changes.items())
    summary = f"{title}: {descr}" if title else f"{descr[0].upper()}{descr[1:]}"
    message = f"{summary}. This reduces vehicle stability; the driver must say 'confirm' first." if needs_confirm else f"{summary}."
    return Plan(changes, message, needs_confirm, changed, summary)


def describe_levels(levels: dict) -> str:
    return ", ".join(f"{_name(f)} {levels[f]}" for f in specs.function_ids() if f in levels) + "."
