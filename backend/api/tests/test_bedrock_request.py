"""Checks the Bedrock Converse request against botocore's service model (Stubber validates parameters)."""

import boto3
from botocore.stub import ANY, Stubber

from vdvc_api import llm


def test_converse_request_is_valid(monkeypatch):
    client = boto3.client("bedrock-runtime", region_name="eu-central-1", aws_access_key_id="x", aws_secret_access_key="x")
    stub = Stubber(client)
    stub.add_response(
        "converse",
        {
            "output": {"message": {"role": "assistant", "content": [{"toolUse": {"toolUseId": "t1", "name": "adjust_vehicle_dynamics", "input": {"changes": [{"function": "steering_response", "mode": "increase", "value": 1}]}}}]}},
            "stopReason": "tool_use",
            "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
            "metrics": {"latencyMs": 1},
        },
        {"modelId": "test-model", "system": ANY, "messages": ANY, "inferenceConfig": ANY, "toolConfig": ANY},
    )
    monkeypatch.setattr(llm, "_client", client)
    monkeypatch.setenv("INTERPRETER", "bedrock")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "test-model")
    with stub:
        call, label = llm.interpret("the car understeers", {"steering_response": 7})
    assert label == "bedrock:test-model"
    assert call["name"] == "adjust_vehicle_dynamics"


def test_falls_back_to_rules_on_error(monkeypatch):
    client = boto3.client("bedrock-runtime", region_name="eu-central-1", aws_access_key_id="x", aws_secret_access_key="x")
    stub = Stubber(client)
    stub.add_client_error("converse", service_error_code="AccessDeniedException", http_status_code=403)
    monkeypatch.setattr(llm, "_client", client)
    monkeypatch.setenv("INTERPRETER", "bedrock")
    monkeypatch.setenv("BEDROCK_MODEL_ID", "test-model")
    with stub:
        call, label = llm.interpret("set traction control to 6", {})
    assert label.startswith("rules") and call["input"]["changes"][0]["value"] == 6
