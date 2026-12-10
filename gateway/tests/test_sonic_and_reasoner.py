import asyncio
import base64
import json

from vdvc_gateway import specs
from vdvc_gateway.config import Config
from vdvc_gateway.reasoner import Reasoner, build_user_message, parse_answer
from vdvc_gateway.sonic import OutputParser, events


class H:
    def __init__(self):
        self.calls = []

    async def on_audio(self, pcm):
        self.calls.append(("audio", len(pcm)))

    async def on_transcript(self, role, text, final):
        self.calls.append(("text", role, text))

    async def on_tool_use(self, tid, name, args):
        self.calls.append(("tool", tid, name, args))

    async def on_interrupted(self):
        self.calls.append(("interrupted",))

    async def on_closed(self, error):
        self.calls.append(("closed", error))


def test_tool_config_has_json_string_schemas():
    cfg = specs.sonic_tool_config()
    names = [t["toolSpec"]["name"] for t in cfg["tools"]]
    assert names == ["adjust_vehicle_dynamics", "apply_preset", "confirm_pending_action", "cancel_last_command", "get_current_settings", "consult_reasoner"]
    for t in cfg["tools"]:
        assert isinstance(t["toolSpec"]["inputSchema"]["json"], str)
        assert json.loads(t["toolSpec"]["inputSchema"]["json"])["type"] == "object"
    assert specs.vehicle_tool_names() == set(names) - {"consult_reasoner"}


def test_event_shapes():
    ps = events.prompt_start("p", "matthew", specs.sonic_tool_config())["event"]["promptStart"]
    assert ps["audioOutputConfiguration"]["sampleRateHertz"] == 24000 and ps["toolUseOutputConfiguration"]["mediaType"] == "application/json"
    ac = events.audio_content("p", "a")["event"]["contentStart"]
    assert ac["audioInputConfiguration"]["sampleRateHertz"] == 16000 and ac["interactive"] is True and ac["role"] == "USER"
    ai = events.audio_input("p", "a", b"\x01\x02")["event"]["audioInput"]
    assert base64.b64decode(ai["content"]) == b"\x01\x02"
    tr = events.tool_result_start("p", "r", "tu-1")["event"]["contentStart"]
    assert tr["role"] == "TOOL" and tr["toolResultInputConfiguration"]["toolUseId"] == "tu-1"
    assert json.loads(events.tool_result("p", "r", {"status": "applied"})["event"]["toolResult"]["content"]) == {"status": "applied"}


def test_output_parser():
    h = H()
    p = OutputParser(h)
    seq = [
        {"event": {"contentStart": {"contentId": "u1", "role": "USER", "type": "TEXT"}}},
        {"event": {"textOutput": {"contentId": "u1", "role": "USER", "content": "set traction to six"}}},
        {"event": {"toolUse": {"toolUseId": "tu-1", "toolName": "adjust_vehicle_dynamics", "content": json.dumps({"changes": [{"function": "traction_control", "mode": "set", "value": 6}]})}}},
        {"event": {"contentStart": {"contentId": "s1", "role": "ASSISTANT", "type": "TEXT", "additionalModelFields": json.dumps({"generationStage": "SPECULATIVE"})}}},
        {"event": {"textOutput": {"contentId": "s1", "role": "ASSISTANT", "content": "Setting it now"}}},
        {"event": {"audioOutput": {"contentId": "x", "content": base64.b64encode(b"\x00" * 960).decode()}}},
        {"event": {"contentStart": {"contentId": "f1", "role": "ASSISTANT", "type": "TEXT", "additionalModelFields": json.dumps({"generationStage": "FINAL"})}}},
        {"event": {"textOutput": {"contentId": "f1", "role": "ASSISTANT", "content": "Traction control is now six."}}},
        {"event": {"textOutput": {"contentId": "f1", "role": "ASSISTANT", "content": '{ "interrupted" : true }'}}},
        {"event": {"contentEnd": {"contentId": "f1", "stopReason": "INTERRUPTED"}}},
    ]

    async def go():
        for ev in seq:
            await p.feed(ev)

    asyncio.run(go())
    assert h.calls[0] == ("text", "USER", "set traction to six")
    assert h.calls[1][0] == "tool" and h.calls[1][3]["changes"][0]["value"] == 6
    assert ("text", "ASSISTANT", "Setting it now") not in h.calls  # speculative text hidden
    assert ("audio", 960) in h.calls and ("text", "ASSISTANT", "Traction control is now six.") in h.calls
    assert h.calls.count(("interrupted",)) == 2


def test_reasoner_parsing_and_fallback():
    out = parse_answer('Sure:\n```json\n{"advice": "Add one step of steering response.", "recommended_changes": [{"function": "steering_response", "mode": "increase", "value": 1}, {"function": "wings", "mode": "set", "value": 3}], "needs_confirmation": false}\n```')
    assert out["recommended_changes"] == [{"function": "steering_response", "mode": "increase", "value": 1}]
    assert parse_answer("no json here")["advice"] == "no json here"
    assert "Current levels" in build_user_message("pushes wide", "wet", {"levels": {"balance": 5}, "vehicle_speed_kph": 0})

    class Client:
        def __init__(self):
            self.models = []

        def converse(self, modelId, **kw):
            self.models.append(modelId)
            if "anthropic" in modelId:
                raise RuntimeError("AccessDeniedException: use case form")
            return {"output": {"message": {"content": [{"text": '{"advice": "ok", "recommended_changes": []}'}]}}}

    r = Reasoner.__new__(Reasoner)
    r.model_id, r.fallback_model_id, r._client = "global.anthropic.claude-sonnet-4-6", "apac.amazon.nova-lite-v1:0", Client()
    out = r.ask_sync("understeer")
    assert out["status"] == "ok" and out["model"] == "apac.amazon.nova-lite-v1:0"
    assert r._client.models == ["global.anthropic.claude-sonnet-4-6", "apac.amazon.nova-lite-v1:0"]


def test_config_fallback_profile(monkeypatch):
    monkeypatch.setenv("BEDROCK_REGION", "eu-north-1")
    assert Config.from_env().reasoner_fallback_model_id == "eu.amazon.nova-lite-v1:0"
    monkeypatch.setenv("BEDROCK_REGION", "ap-northeast-1")
    assert Config.from_env().reasoner_fallback_model_id == "apac.amazon.nova-lite-v1:0"
