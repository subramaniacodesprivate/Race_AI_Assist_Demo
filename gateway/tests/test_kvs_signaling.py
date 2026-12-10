"""KVS signaling helpers. The presign vector is shared with the Android app (SigV4Test.kt) and was
cross-checked against botocore's SigV4QueryAuth (with an empty-payload hash)."""

import datetime as dt
import json
from urllib.parse import parse_qs, urlsplit

from vdvc_gateway.kvs_signaling import decode_payload, encode_payload, parse_message, presign_wss_url, to_aiortc_candidate

VECTOR = dict(
    endpoint="wss://v-1a2b3c4d.kinesisvideo.ap-south-1.amazonaws.com",
    query={"X-Amz-ChannelARN": "arn:aws:kinesisvideo:ap-south-1:123456789012:channel/vdvc-voice/1765350000000", "X-Amz-ClientId": "phone-test"},
    access_key="AKIDEXAMPLE",
    secret_key="wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
    session_token="IQoJb3JpZ2luX2VjEXAMPLE/token+abc==",
    region="ap-south-1",
    now=dt.datetime(2026, 12, 10, 8, 30, 0, tzinfo=dt.timezone.utc),
)
SIGNATURE = "51d4e962be6896df72bfa530b0a9df79d288d0f1d03db6c0065cf38d29272abc"


def test_presigned_url_vector():
    url = presign_wss_url(VECTOR["endpoint"], VECTOR["query"], **{k: v for k, v in VECTOR.items() if k not in ("endpoint", "query")})
    parts = urlsplit(url)
    assert parts.scheme == "wss" and parts.path == "/"
    q = parse_qs(parts.query)
    assert q["X-Amz-Signature"] == [SIGNATURE]
    assert q["X-Amz-Credential"] == ["AKIDEXAMPLE/20261210/ap-south-1/kinesisvideo/aws4_request"]
    assert q["X-Amz-Security-Token"] == [VECTOR["session_token"]]
    assert "%2F" in url and "%3A" in url and "+" not in parts.query  # RFC 3986 encoding


def test_payload_roundtrip_and_parse():
    p = encode_payload({"type": "offer", "sdp": "v=0\r\n"})
    assert decode_payload(p)["sdp"] == "v=0\r\n"
    m = parse_message(json.dumps({"messageType": "SDP_OFFER", "messagePayload": p, "senderClientId": "phone-1"}))
    assert m.type == "SDP_OFFER" and m.sender == "phone-1" and m.payload["type"] == "offer"
    assert parse_message("") is None and parse_message("[]") is None and parse_message("{}") is None
    err = parse_message(json.dumps({"messageType": "STATUS_RESPONSE", "statusResponse": {"statusCode": "400"}}))
    assert err.payload["statusCode"] == "400"


def test_candidate_conversion():
    c = to_aiortc_candidate({"candidate": "candidate:842163049 1 udp 1677729535 203.0.113.7 46154 typ srflx raddr 10.0.0.2 rport 46154", "sdpMid": "0", "sdpMLineIndex": 0})
    assert c.ip == "203.0.113.7" and c.port == 46154 and c.type == "srflx" and c.sdpMid == "0"
    assert to_aiortc_candidate({"candidate": ""}) is None
