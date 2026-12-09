"""Shared specs bundled with the Lambda (copied from /specs by scripts/sync-specs.sh)."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path


def _dir() -> Path:
    env = os.environ.get("VDVC_SPECS_DIR")
    if env:
        return Path(env)
    here = Path(__file__).resolve().parent
    for c in (here.parent / "specs", here.parents[2] / "specs"):
        if (c / "functions.json").exists():
            return c
    raise FileNotFoundError("specs not found; run scripts/sync-specs.sh")


@lru_cache(maxsize=1)
def functions() -> list[dict]:
    return json.loads((_dir() / "functions.json").read_text())["functions"]


@lru_cache(maxsize=1)
def presets() -> dict[str, dict]:
    return {p["id"]: p for p in json.loads((_dir() / "presets.json").read_text())["presets"]}


@lru_cache(maxsize=1)
def tools() -> list[dict]:
    return json.loads((_dir() / "llm" / "tools.json").read_text())["tools"]


@lru_cache(maxsize=1)
def system_prompt() -> str:
    return (_dir() / "llm" / "system-prompt.md").read_text()


def function_ids() -> list[str]:
    return [f["id"] for f in functions()]


def function(fid: str) -> dict:
    for f in functions():
        if f["id"] == fid:
            return f
    raise KeyError(fid)


def default_levels() -> dict[str, int]:
    return {f["id"]: int(f["default_level"]) for f in functions()}
