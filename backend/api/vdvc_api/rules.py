"""Deterministic fallback interpreter.

Produces the same tool calls as the LLM for common phrasings. Used when
INTERPRETER=rules, or when the Bedrock call fails, so the demo keeps working
without model access. It is intentionally simple; the LLM handles free phrasing.
"""

from __future__ import annotations

import re

NUMBERS = {
    "zero": 0, "null": 0, "one": 1, "eins": 1, "two": 2, "zwei": 2, "three": 3, "drei": 3, "four": 4, "vier": 4,
    "five": 5, "fünf": 5, "fuenf": 5, "six": 6, "sechs": 6, "seven": 7, "sieben": 7, "eight": 8, "acht": 8,
    "nine": 9, "neun": 9, "ten": 10, "zehn": 10,
}

FUNCTIONS = [
    ("brake_balance", r"brake[\s-]*balance|bremsbalance|brems[\s-]*balance|brake bias"),
    ("traction_control", r"traction|traktion|wheel\s*spin|tc\b"),
    ("steering_response", r"steering|lenkung|turn[\s-]*in|rear[\s-]*wheel"),
    ("esp_stabilization", r"\besp\b|stabili[sz]ation|stabilisierung|stability|\bivc\b"),
    ("balance", r"\bbalance\b|freerolling|free[\s-]*rolling"),
]

_NUM = r"(\d{1,2}|" + "|".join(NUMBERS) + r")"


def _num(token: str) -> int:
    return int(token) if token.isdigit() else NUMBERS[token]


def _find_function(text: str) -> str | None:
    for fid, pattern in FUNCTIONS:
        if re.search(pattern, text):
            return fid
    return None


def interpret(transcript: str) -> dict:
    t = transcript.lower().strip().rstrip(".!?")

    if re.fullmatch(r"(yes|yeah|confirm(ed)?|bestätigen|bestaetigen|ja|do it|yes,? do it|confirm it)( please)?", t):
        return {"name": "confirm_pending_action", "input": {}}
    if re.search(r"\b(cancel|undo|abbrechen|rückgängig|go back)\b", t):
        return {"name": "cancel_last_command", "input": {}}
    if re.search(r"\b(what|which|current|status|show)\b.*\b(setting|settings|level|levels|setup)\b", t):
        return {"name": "get_current_settings", "input": {}}

    if re.search(r"\b(wet|rain|regen|nass)\b", t):
        return {"name": "apply_preset", "input": {"preset": "wet_track"}}
    if re.search(r"\b(dry track|track mode|track setup|race mode|trocken)\b", t):
        return {"name": "apply_preset", "input": {"preset": "dry_track"}}
    if re.search(r"\b(street|road|normal|comfort|straße|strasse)\b.*\b(mode|setup|settings)\b", t):
        return {"name": "apply_preset", "input": {"preset": "street"}}

    fid = _find_function(t)

    if fid == "esp_stabilization" and re.search(r"\b(off|aus|disable|deactivate)\b", t):
        return {"name": "adjust_vehicle_dynamics", "input": {"changes": [{"function": "esp_stabilization", "mode": "set", "value": 0}]}}

    if re.search(r"understeer|untersteuer|won'?t turn|pushes wide|sharper|more direct|direkter", t):
        return {"name": "adjust_vehicle_dynamics", "input": {"changes": [{"function": "steering_response", "mode": "increase", "value": 1}]}}
    if re.search(r"oversteer|übersteuer|uebersteuer|too loose|rear steps out", t):
        return {"name": "adjust_vehicle_dynamics", "input": {"changes": [{"function": "balance", "mode": "decrease", "value": 1}]}}

    if fid:
        m = re.search(r"\b(?:to|auf|at|level)\s+(?:level\s+)?" + _NUM + r"\b", t)
        if m and not re.search(r"\bby\s+" + _NUM, t):
            return {"name": "adjust_vehicle_dynamics", "input": {"changes": [{"function": fid, "mode": "set", "value": _num(m.group(1))}]}}
        amount = 1
        m = re.search(r"\b(?:by|um)\s+" + _NUM + r"\b", t)
        if m:
            amount = _num(m.group(1))
        elif re.search(r"\ba lot\b|\bmuch\b|\bviel\b", t):
            amount = 3
        elif re.search(r"\bslightly\b|\ba bit\b|\ba little\b|\betwas\b", t):
            amount = 1
        if re.search(r"\b(increase|raise|more|higher|up|erhöhe|erhoehe|mehr|höher|stronger|rearward|to the rear)\b", t):
            return {"name": "adjust_vehicle_dynamics", "input": {"changes": [{"function": fid, "mode": "increase", "value": amount}]}}
        if re.search(r"\b(decrease|lower|reduce|less|down|weniger|verringere|niedriger|weaker|forward|to the front)\b", t):
            return {"name": "adjust_vehicle_dynamics", "input": {"changes": [{"function": fid, "mode": "decrease", "value": amount}]}}

    return {"name": "clarify", "input": {"question": "Which setting should I change: balance, brake balance, steering response, traction control or ESP stabilization?"}}
