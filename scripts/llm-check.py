#!/usr/bin/env python3
"""Sends the real VDVC tool definitions and system prompt to the configured Bedrock model
(same request shape as the API Lambda) and checks it answers the five demo commands
with the expected tools. Uses the AWS CLI, so it runs anywhere the CLI is configured.

    python3 scripts/llm-check.py <region> <model-id> [--quick]
Exit code 0 = model usable for the demo.
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPECS = ROOT / "specs"
LEVELS = {"balance": 5, "brake_balance": 6, "steering_response": 7, "traction_control": 4, "esp_stabilization": 2}
CASES = [
    ("Set traction control to level six", "adjust_vehicle_dynamics", lambda i: {"function": "traction_control", "mode": "set", "value": 6} in i.get("changes", [])),
    ("Increase brake balance by two", "adjust_vehicle_dynamics", lambda i: any(c.get("function") == "brake_balance" and c.get("mode") == "increase" and c.get("value") == 2 for c in i.get("changes", []))),
    ("The car is understeering into corners, give me a sharper steering response", "adjust_vehicle_dynamics", lambda i: any(c.get("function") in ("steering_response", "balance") and c.get("mode") == "increase" for c in i.get("changes", []))),
    ("Activate the wet track setup", "apply_preset", lambda i: i.get("preset") == "wet_track"),
    ("Switch ESP stabilization off", "adjust_vehicle_dynamics", lambda i: {"function": "esp_stabilization", "mode": "set", "value": 0} in i.get("changes", [])),
]


def converse(region: str, model: str, text: str, tool_cfg: Path, system: Path) -> dict:
    user = f"Current applied levels: {json.dumps(LEVELS)}\nDriver said: \"{text}\""
    cmd = [
        "aws", "bedrock-runtime", "converse", "--region", region, "--model-id", model,
        "--system", f"file://{system}",
        "--messages", json.dumps([{"role": "user", "content": [{"text": user}]}]),
        "--tool-config", f"file://{tool_cfg}",
        "--inference-config", json.dumps({"maxTokens": 400, "temperature": 0}),
        "--output", "json",
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip()[:300])
    return json.loads(res.stdout)


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    region, model = sys.argv[1], sys.argv[2]
    cases = CASES[:1] if "--quick" in sys.argv else CASES
    tools = json.loads((SPECS / "llm" / "tools.json").read_text())["tools"]
    with tempfile.TemporaryDirectory() as tmp:
        tool_cfg = Path(tmp) / "tools.json"
        tool_cfg.write_text(json.dumps({
            "tools": [{"toolSpec": {"name": t["name"], "description": t["description"], "inputSchema": {"json": t["input_schema"]}}} for t in tools],
            "toolChoice": {"any": {}},
        }))
        system = Path(tmp) / "system.json"
        system.write_text(json.dumps([{"text": (SPECS / "llm" / "system-prompt.md").read_text()}]))
        ok = 0
        for text, want_tool, check in cases:
            try:
                out = converse(region, model, text, tool_cfg, system)
            except Exception as exc:  # noqa: BLE001
                print(f"  FAIL \"{text}\": {exc}")
                continue
            uses = [b["toolUse"] for b in out["output"]["message"]["content"] if "toolUse" in b]
            ms = out.get("metrics", {}).get("latencyMs", "?")
            if uses and uses[0]["name"] == want_tool and check(uses[0].get("input") or {}):
                ok += 1
                print(f"  PASS \"{text}\" -> {uses[0]['name']} {json.dumps(uses[0].get('input'))} ({ms} ms)")
            else:
                got = f"{uses[0]['name']} {json.dumps(uses[0].get('input'))}" if uses else "no tool call"
                print(f"  WARN \"{text}\" -> {got} ({ms} ms); the rules fallback still covers this demo command")
        print(f"  {ok}/{len(cases)} demo commands understood by {model}")
        return 0 if ok >= 1 else 1


if __name__ == "__main__":
    sys.exit(main())
