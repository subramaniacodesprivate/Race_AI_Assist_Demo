"""consult_reasoner: Claude Sonnet (Bedrock Converse) for decisions the speech model should not take alone.

Nova 2 Sonic answers simple commands in well under a second. When the driver describes a problem
("the car pushes wide in slow corners and the rear is nervous on the brakes") Sonic says a short
filler and calls ``consult_reasoner``; this module asks Claude Sonnet (3-5 s) and returns advice and
recommended changes. Sonic speaks the advice and applies changes only after the driver agrees.
Falls back to a small model if Sonnet is not enabled in the account.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time

from . import specs

log = logging.getLogger("reasoner")

FUNCTION_IDS = {"balance", "brake_balance", "steering_response", "traction_control", "esp_stabilization"}


def build_user_message(question: str, conditions: str, state: dict | None) -> str:
    state = state or {}
    lines = [f"Driver: {question.strip()[:500]}"]
    if conditions:
        lines.append(f"Conditions: {conditions.strip()[:200]}")
    if state.get("levels"):
        lines.append("Current levels: " + json.dumps(state["levels"], sort_keys=True))
    if "vehicle_speed_kph" in state:
        lines.append(f"Vehicle speed: {state['vehicle_speed_kph']} km/h")
    return "\n".join(lines)


def parse_answer(text: str) -> dict:
    """Extracts and sanitises the JSON answer; tolerant to prose or code fences around it."""
    m = re.search(r"\{.*\}", text or "", re.S)
    data: dict = {}
    if m:
        try:
            data = json.loads(m.group(0))
        except ValueError:
            data = {}
    advice = str(data.get("advice") or (text or "").strip())[:400] or "I have no recommendation for that."
    changes = []
    for c in data.get("recommended_changes") or []:
        if not isinstance(c, dict) or c.get("function") not in FUNCTION_IDS or c.get("mode") not in ("set", "increase", "decrease"):
            continue
        try:
            v = int(c.get("value"))
        except (TypeError, ValueError):
            continue
        if 0 <= v <= 10:
            changes.append({"function": c["function"], "mode": c["mode"], "value": v})
    return {"advice": advice, "recommended_changes": changes[:3], "needs_confirmation": bool(data.get("needs_confirmation", False))}


class Reasoner:
    def __init__(self, region: str, model_id: str, fallback_model_id: str = "", session=None):
        import boto3
        from botocore.config import Config

        self.model_id = model_id
        self.fallback_model_id = fallback_model_id
        self._client = (session or boto3.Session()).client("bedrock-runtime", region_name=region, config=Config(read_timeout=20, retries={"max_attempts": 2, "mode": "standard"}))

    def _converse(self, model_id: str, user: str) -> str:
        resp = self._client.converse(
            modelId=model_id,
            system=[{"text": specs.reasoner_prompt()}],
            messages=[{"role": "user", "content": [{"text": user}]}],
            inferenceConfig={"maxTokens": 400, "temperature": 0.2},
        )
        return "".join(b.get("text", "") for b in resp["output"]["message"]["content"])

    def ask_sync(self, question: str, conditions: str = "", state: dict | None = None) -> dict:
        user = build_user_message(question, conditions, state)
        t0 = time.monotonic()
        last_err = None
        for model in [self.model_id, self.fallback_model_id]:
            if not model:
                continue
            try:
                out = parse_answer(self._converse(model, user))
                out.update({"status": "ok", "model": model, "latency_ms": {"reasoner": int((time.monotonic() - t0) * 1000)}})
                return out
            except Exception as exc:  # noqa: BLE001 - try the fallback, then report
                last_err = exc
                log.warning("reasoner %s failed: %s", model, exc)
        return {"status": "error", "message": f"The engineering model is not available ({type(last_err).__name__}). Answer from your own knowledge, briefly."}

    async def ask(self, question: str, conditions: str = "", state: dict | None = None) -> dict:
        return await asyncio.to_thread(self.ask_sync, question, conditions, state)
