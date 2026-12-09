"""Interprets a transcript into one tool call using Amazon Bedrock (Converse API).

The LLM only selects a tool and its arguments. It never sees or produces CAN data,
and its output is validated by planner.validate_tool_call before anything is sent.
"""

from __future__ import annotations

import json
import logging
import os

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from . import rules, specs

log = logging.getLogger(__name__)

_client = None


def _bedrock():
    global _client
    if _client is None:
        _client = boto3.client("bedrock-runtime", config=Config(connect_timeout=3, read_timeout=8, retries={"max_attempts": 2, "mode": "standard"}))
    return _client


def _tool_config(force: bool) -> dict:
    cfg = {"tools": [{"toolSpec": {"name": t["name"], "description": t["description"], "inputSchema": {"json": t["input_schema"]}}} for t in specs.tools()]}
    if force:
        cfg["toolChoice"] = {"any": {}}
    return cfg


def _call_bedrock(model_id: str, transcript: str, levels: dict) -> dict:
    user = f"Current applied levels: {json.dumps(levels)}\nDriver said: \"{transcript}\""
    kwargs = dict(
        modelId=model_id,
        system=[{"text": specs.system_prompt()}],
        messages=[{"role": "user", "content": [{"text": user}]}],
        inferenceConfig={"maxTokens": 400, "temperature": 0},
    )
    try:
        resp = _bedrock().converse(toolConfig=_tool_config(force=True), **kwargs)
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ValidationException":
            raise
        # Some models do not support toolChoice "any"; retry with automatic tool choice.
        resp = _bedrock().converse(toolConfig=_tool_config(force=False), **kwargs)
    for block in resp["output"]["message"]["content"]:
        if "toolUse" in block:
            return {"name": block["toolUse"]["name"], "input": block["toolUse"].get("input") or {}}
    text = " ".join(b.get("text", "") for b in resp["output"]["message"]["content"]).strip()
    return {"name": "clarify", "input": {"question": text[:200] or "Could you repeat that?"}}


def interpret(transcript: str, levels: dict) -> tuple[dict, str]:
    """Returns (tool_call, interpreter_label)."""
    mode = os.environ.get("INTERPRETER", "bedrock")
    model_id = os.environ.get("BEDROCK_MODEL_ID", "")
    if mode == "bedrock" and model_id:
        try:
            return _call_bedrock(model_id, transcript, levels), f"bedrock:{model_id}"
        except (ClientError, BotoCoreError, KeyError) as exc:
            log.warning("Bedrock call failed, falling back to rules: %s", exc)
            return rules.interpret(transcript), "rules (bedrock fallback)"
    return rules.interpret(transcript), "rules"
