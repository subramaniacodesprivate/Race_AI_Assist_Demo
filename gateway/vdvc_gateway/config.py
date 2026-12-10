"""Gateway configuration from environment variables (written by the installer from CDK outputs)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _fallback_profile(region: str) -> str:
    geo = "apac" if region.startswith("ap-") else "eu" if region.startswith("eu-") else "us"
    return f"{geo}.amazon.nova-lite-v1:0"


@dataclass
class Config:
    voice_channel_arn: str = ""
    vehicle_channel_arn: str = ""
    ccu_ids: list[str] = field(default_factory=lambda: ["ccu-sim-01"])
    region: str = "ap-south-1"  # KVS region (the stack's region)
    bedrock_region: str = "ap-northeast-1"  # where Nova 2 Sonic runs (in-region only)
    sonic_model_id: str = "amazon.nova-2-sonic-v1:0"
    sonic_voice_id: str = "matthew"
    reasoner_model_id: str = "global.anthropic.claude-sonnet-4-6"
    reasoner_fallback_model_id: str = ""
    max_phone_sessions: int = 2
    session_max_s: int = 450  # Bedrock closes a bidirectional stream after 8 minutes
    tool_timeout_s: float = 6.0

    @classmethod
    def from_env(cls) -> "Config":
        e = os.environ
        region = e.get("AWS_REGION") or e.get("AWS_DEFAULT_REGION") or "ap-south-1"
        bedrock_region = e.get("BEDROCK_REGION", "ap-northeast-1")
        return cls(
            voice_channel_arn=e.get("VDVC_VOICE_CHANNEL_ARN", ""),
            vehicle_channel_arn=e.get("VDVC_VEHICLE_CHANNEL_ARN", ""),
            ccu_ids=[x.strip() for x in e.get("VDVC_CCU_IDS", "ccu-sim-01").split(",") if x.strip()],
            region=region,
            bedrock_region=bedrock_region,
            sonic_model_id=e.get("SONIC_MODEL_ID", "amazon.nova-2-sonic-v1:0"),
            sonic_voice_id=e.get("SONIC_VOICE_ID", "matthew"),
            reasoner_model_id=e.get("REASONER_MODEL_ID", "global.anthropic.claude-sonnet-4-6"),
            reasoner_fallback_model_id=e.get("REASONER_FALLBACK_MODEL_ID") or _fallback_profile(bedrock_region),
            max_phone_sessions=int(e.get("MAX_PHONE_SESSIONS", "2")),
            session_max_s=int(e.get("SESSION_MAX_S", "450")),
            tool_timeout_s=float(e.get("TOOL_TIMEOUT_S", "6")),
        )
