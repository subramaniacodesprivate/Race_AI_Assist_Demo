"""Shared specs (copied to gateway/specs by scripts/sync-specs.sh; tests read /specs)."""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path


def specs_dir() -> Path:
    env = os.environ.get("VDVC_SPECS_DIR")
    if env:
        return Path(env)
    here = Path(__file__).resolve().parent
    for c in (here.parent / "specs", here.parents[1] / "specs"):
        if (c / "functions.json").exists():
            return c
    raise FileNotFoundError("specs not found; run scripts/sync-specs.sh or set VDVC_SPECS_DIR")


@lru_cache(maxsize=1)
def tools() -> list[dict]:
    return json.loads((specs_dir() / "llm" / "tools.json").read_text())["tools"]


@lru_cache(maxsize=1)
def functions() -> list[dict]:
    return json.loads((specs_dir() / "functions.json").read_text())["functions"]


@lru_cache(maxsize=1)
def system_prompt() -> str:
    return (specs_dir() / "llm" / "system-prompt.md").read_text().strip()


@lru_cache(maxsize=1)
def reasoner_prompt() -> str:
    return (specs_dir() / "llm" / "reasoner-prompt.md").read_text().strip()


def vehicle_tool_names() -> set[str]:
    return {t["name"] for t in tools() if t.get("target", "ccu") == "ccu"}


def sonic_tool_config() -> dict:
    """promptStart.toolConfiguration for Nova Sonic: the input schema is passed as a JSON *string*."""
    return {
        "tools": [
            {"toolSpec": {"name": t["name"], "description": t["description"], "inputSchema": {"json": json.dumps(t["input_schema"])}}}
            for t in tools()
        ]
    }
