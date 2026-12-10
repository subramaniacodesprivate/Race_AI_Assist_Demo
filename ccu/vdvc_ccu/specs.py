"""Loads the shared specs (functions catalogue and DBC).

The specs live in the repository's top-level ``specs/`` folder. ``scripts/sync-specs.sh``
copies them into ``ccu/specs/`` so the CCU package is self-contained when deployed.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


def specs_dir() -> Path:
    env = os.environ.get("VDVC_SPECS_DIR")
    if env:
        return Path(env)
    here = Path(__file__).resolve().parent
    for candidate in (here.parent / "specs", here.parent.parent / "specs"):
        if (candidate / "functions.json").exists():
            return candidate
    raise FileNotFoundError("specs directory not found; set VDVC_SPECS_DIR")


@dataclass(frozen=True)
class FunctionSpec:
    id: str
    display_name: str
    req_signal: str
    sts_signal: str
    default_level: int
    min_without_confirmation: int
    max_speed_kph_for_off: float | None


@lru_cache(maxsize=1)
def functions() -> tuple[FunctionSpec, ...]:
    data = json.loads((specs_dir() / "functions.json").read_text())
    out = []
    for f in data["functions"]:
        safety = f.get("safety", {})
        out.append(
            FunctionSpec(
                id=f["id"],
                display_name=f["display_name"],
                req_signal=f["can_request_signal"],
                sts_signal=f["can_status_signal"],
                default_level=int(f["default_level"]),
                min_without_confirmation=int(safety.get("min_without_confirmation", 0)),
                max_speed_kph_for_off=safety.get("max_speed_kph_for_off"),
            )
        )
    return tuple(out)


def function_ids() -> list[str]:
    return [f.id for f in functions()]


def function_by_id(fid: str) -> FunctionSpec:
    for f in functions():
        if f.id == fid:
            return f
    raise KeyError(fid)


def default_levels() -> dict[str, int]:
    return {f.id: f.default_level for f in functions()}


def dbc_path() -> Path:
    return specs_dir() / "can" / "vdvc.dbc"


@lru_cache(maxsize=1)
def presets() -> dict[str, dict]:
    data = json.loads((specs_dir() / "presets.json").read_text())
    return {p["id"]: p for p in data["presets"]}


@lru_cache(maxsize=1)
def tools() -> list[dict]:
    return json.loads((specs_dir() / "llm" / "tools.json").read_text())["tools"]


def ccu_tool_names() -> list[str]:
    """Tools answered on the vehicle (tool2can-MCP); the others are answered in the cloud."""
    return [t["name"] for t in tools() if t.get("target", "ccu") == "ccu"]
