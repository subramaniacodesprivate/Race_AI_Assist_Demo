"""Amazon Kinesis Video Streams (KVS) WebRTC signaling client, shared by the cloud gateway
(MASTER) and the CCU v2c-pipeline (VIEWER).

Single source: ``shared/kvs_signaling.py``. ``scripts/sync-specs.sh`` copies it into
``gateway/vdvc_gateway`` and ``ccu/vdvc_ccu`` (the copies are git-ignored).

KVS only brokers the WebRTC handshake: SDP offer/answer and ICE candidates travel as small JSON
messages over a SigV4-presigned WebSocket; TURN credentials come from GetIceServerConfig.
The presigned URL is built exactly like the official KVS JavaScript SDK (SigV4RequestSigner),
and the Android app (``android/.../SigV4.kt``) uses the same algorithm and the same test vector.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime as dt
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator
from urllib.parse import quote

log = logging.getLogger("kvs-signaling")

ALGORITHM = "AWS4-HMAC-SHA256"
SERVICE = "kinesisvideo"


# ------------------------------------------------------------------ SigV4 presigned WSS URL
def _uri_encode(value: str) -> str:
    """RFC 3986 encoding as required by SigV4 (everything except unreserved characters)."""
    return quote(value, safe="-_.~")


def _query_string(params: dict[str, str]) -> str:
    return "&".join(f"{_uri_encode(k)}={_uri_encode(v)}" for k, v in sorted(params.items()))


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret_key: str, date: str, region: str, service: str) -> bytes:
    k = _hmac(("AWS4" + secret_key).encode("utf-8"), date)
    k = _hmac(k, region)
    k = _hmac(k, service)
    return _hmac(k, "aws4_request")


def presign_wss_url(
    endpoint: str,
    query: dict[str, str],
    *,
    access_key: str,
    secret_key: str,
    session_token: str | None,
    region: str,
    now: dt.datetime | None = None,
    expires: int = 299,
    service: str = SERVICE,
) -> str:
    """Returns ``wss://host/?...&X-Amz-Signature=...`` for the KVS signaling WebSocket."""
    if not endpoint.startswith("wss://") or "?" in endpoint:
        raise ValueError("endpoint must be a wss:// URL without a query string")
    now = now or dt.datetime.now(dt.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date = now.strftime("%Y%m%d")
    rest = endpoint[len("wss://") :]
    slash = rest.find("/")
    host, path = (rest, "/") if slash < 0 else (rest[:slash], rest[slash:])
    scope = f"{date}/{region}/{service}/aws4_request"
    params = dict(query)
    params.update(
        {
            "X-Amz-Algorithm": ALGORITHM,
            "X-Amz-Credential": f"{access_key}/{scope}",
            "X-Amz-Date": amz_date,
            "X-Amz-Expires": str(expires),
            "X-Amz-SignedHeaders": "host",
        }
    )
    if session_token:
        params["X-Amz-Security-Token"] = session_token
    canonical_query = _query_string(params)
    payload_hash = hashlib.sha256(b"").hexdigest()
    canonical_request = "\n".join(["GET", path, canonical_query, f"host:{host}\n", "host", payload_hash])
    string_to_sign = "\n".join([ALGORITHM, amz_date, scope, hashlib.sha256(canonical_request.encode()).hexdigest()])
    signature = hmac.new(_signing_key(secret_key, date, region, service), string_to_sign.encode(), hashlib.sha256).hexdigest()
    params["X-Amz-Signature"] = signature
    return f"wss://{host}{path}?{_query_string(params)}"


# ------------------------------------------------------------------ message helpers
def encode_payload(obj: dict) -> str:
    return base64.b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode()


def decode_payload(payload: str) -> dict:
    return json.loads(base64.b64decode(payload))


@dataclass
class SignalingMessage:
    type: str  # SDP_OFFER | SDP_ANSWER | ICE_CANDIDATE | GO_AWAY | RECONNECT_ICE_SERVER | STATUS_RESPONSE
    payload: dict
    sender: str  # senderClientId ("" for messages from the master)


def parse_message(raw: str | bytes) -> SignalingMessage | None:
    """Parses one message received on the signaling WebSocket. Returns None for keepalives/garbage."""
    if not raw:
        return None
    try:
        msg = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(msg, dict):
        return None
    mtype = str(msg.get("messageType", ""))
    if not mtype:
        return None
    payload: dict = {}
    if msg.get("messagePayload"):
        try:
            payload = decode_payload(msg["messagePayload"])
        except (ValueError, TypeError):
            log.warning("undecodable %s payload", mtype)
            return None
    elif "statusResponse" in msg:
        payload = msg["statusResponse"] or {}
    return SignalingMessage(mtype, payload, str(msg.get("senderClientId", "")))


def candidate_payload(candidate: str, sdp_mid: str | None, sdp_mline_index: int | None) -> dict:
    return {"candidate": candidate, "sdpMid": sdp_mid, "sdpMLineIndex": sdp_mline_index}


def to_aiortc_candidate(payload: dict):
    """Converts a browser/libwebrtc ICE candidate dict into an aiortc RTCIceCandidate (or None)."""
    from aiortc.sdp import candidate_from_sdp

    text = str(payload.get("candidate") or "")
    if not text:
        return None
    if text.startswith("candidate:"):
        text = text[len("candidate:") :]
    cand = candidate_from_sdp(text)
    cand.sdpMid = payload.get("sdpMid")
    cand.sdpMLineIndex = payload.get("sdpMLineIndex")
    return cand


# ------------------------------------------------------------------ client
class SignalingClient:
    """One signaling connection to a KVS channel as MASTER or VIEWER.

    Credentials come from the default boto3 chain (EC2 instance role on AWS).
    """

    def __init__(self, channel_arn: str, role: str, client_id: str | None = None, *, region: str | None = None, session: Any = None):
        if role not in ("MASTER", "VIEWER"):
            raise ValueError("role must be MASTER or VIEWER")
        if role == "VIEWER" and not client_id:
            raise ValueError("a VIEWER needs a client_id")
        import boto3

        self.channel_arn = channel_arn
        self.role = role
        self.client_id = client_id
        self.region = region or channel_arn.split(":")[3]
        self._session = session or boto3.Session(region_name=self.region)
        self._kv = self._session.client("kinesisvideo", region_name=self.region)
        self._endpoints: dict[str, str] | None = None
        self._ice_cache: tuple[float, list[dict]] | None = None
        self._ws = None
        self._send_lock = asyncio.Lock()

    # ---------------- control plane (sync boto3; called via asyncio.to_thread)
    def endpoints(self) -> dict[str, str]:
        if self._endpoints is None:
            resp = self._kv.get_signaling_channel_endpoint(
                ChannelARN=self.channel_arn,
                SingleMasterChannelEndpointConfiguration={"Protocols": ["WSS", "HTTPS"], "Role": self.role},
            )
            self._endpoints = {e["Protocol"]: e["ResourceEndpoint"] for e in resp["ResourceEndpointList"]}
        return self._endpoints

    def ice_servers(self) -> list[dict]:
        """STUN + TURN servers as WebRTC ``iceServers`` dicts. TURN credentials live ~5 min; cached 4 min."""
        if self._ice_cache and time.monotonic() - self._ice_cache[0] < 240:
            return self._ice_cache[1]
        servers: list[dict] = [{"urls": [f"stun:stun.kinesisvideo.{self.region}.amazonaws.com:443"]}]
        sig = self._session.client("kinesis-video-signaling", region_name=self.region, endpoint_url=self.endpoints()["HTTPS"])
        kwargs: dict[str, Any] = {"ChannelARN": self.channel_arn, "Service": "TURN"}
        if self.client_id:
            kwargs["ClientId"] = self.client_id
        for s in sig.get_ice_server_config(**kwargs).get("IceServerList", []):
            servers.append({"urls": list(s["Uris"]), "username": s["Username"], "credential": s["Password"]})
        self._ice_cache = (time.monotonic(), servers)
        return servers

    def signed_url(self) -> str:
        creds = self._session.get_credentials()
        if creds is None:
            raise RuntimeError("no AWS credentials (instance role / environment) for KVS signaling")
        c = creds.get_frozen_credentials()
        query = {"X-Amz-ChannelARN": self.channel_arn}
        if self.role == "VIEWER":
            query["X-Amz-ClientId"] = str(self.client_id)
        return presign_wss_url(self.endpoints()["WSS"], query, access_key=c.access_key, secret_key=c.secret_key, session_token=c.token, region=self.region)

    # ---------------- data plane
    async def connect(self) -> None:
        from websockets.asyncio.client import connect

        url = await asyncio.to_thread(self.signed_url)
        self._ws = await connect(url, ping_interval=20, ping_timeout=20, open_timeout=15, max_size=2**20)
        log.info("signaling connected to %s as %s%s", self.channel_arn.split("/")[1], self.role, f" ({self.client_id})" if self.client_id else "")

    async def close(self) -> None:
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close()
            self._ws = None

    async def messages(self) -> AsyncIterator[SignalingMessage]:
        assert self._ws is not None, "connect() first"
        async for raw in self._ws:
            msg = parse_message(raw)
            if msg is not None:
                yield msg

    async def send(self, action: str, payload: dict, recipient: str | None = None) -> None:
        if self._ws is None:
            raise ConnectionError("signaling not connected")
        body: dict[str, Any] = {"action": action, "messagePayload": encode_payload(payload)}
        if recipient:
            body["recipientClientId"] = recipient
        async with self._send_lock:
            await self._ws.send(json.dumps(body))

    async def send_offer(self, sdp: str) -> None:
        await self.send("SDP_OFFER", {"type": "offer", "sdp": sdp})

    async def send_answer(self, sdp: str, recipient: str) -> None:
        await self.send("SDP_ANSWER", {"type": "answer", "sdp": sdp}, recipient)


def rtc_configuration(ice_servers: list[dict]):
    """aiortc RTCConfiguration from ``ice_servers()``."""
    from aiortc import RTCConfiguration, RTCIceServer

    return RTCConfiguration(iceServers=[RTCIceServer(urls=s["urls"], username=s.get("username"), credential=s.get("credential")) for s in ice_servers])
