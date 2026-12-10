"""Gateway server: KVS WebRTC MASTER on both signaling channels.

    python -m vdvc_gateway --kvs        # run (what the container does)
    python -m vdvc_gateway --selftest   # check Nova 2 Sonic and the reasoner from this host
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import random
import signal
import time

from . import __version__, specs
from .config import Config

log = logging.getLogger("gateway")


async def run_master(signaling, hub, name: str) -> None:
    """Keeps one MASTER signaling connection open and dispatches offers/candidates to ``hub``."""
    backoff = 1.0
    while True:
        started = time.monotonic()
        try:
            await signaling.connect()
            backoff = 1.0
            async for m in signaling.messages():
                if m.type == "SDP_OFFER" and m.sender:
                    asyncio.ensure_future(_answer(signaling, hub, m.sender, m.payload.get("sdp", ""), name))
                elif m.type == "ICE_CANDIDATE" and m.sender:
                    await hub.add_candidate(m.sender, m.payload)
                elif m.type == "STATUS_RESPONSE":
                    log.warning("%s signaling error: %s", name, m.payload)
                elif m.type == "GO_AWAY":
                    log.info("%s signaling GO_AWAY; reconnecting", name)
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("%s signaling connection lost: %s", name, exc)
        finally:
            await signaling.close()
        if time.monotonic() - started > 60:
            backoff = 1.0
        await asyncio.sleep(backoff + random.uniform(0, 0.5))
        backoff = min(backoff * 2, 30.0)


async def _answer(signaling, hub, client_id: str, sdp: str, name: str) -> None:
    try:
        ice = await asyncio.to_thread(signaling.ice_servers)
        answer = await hub.handle_offer(client_id, sdp, ice)
        if answer:
            await signaling.send_answer(answer, client_id)
            log.info("%s: answered %s", name, client_id)
    except Exception:  # noqa: BLE001
        log.exception("%s: offer from %s failed", name, client_id)


def build(cfg: Config):
    from .creds import Boto3CredentialsResolver
    from .phone import PhoneHub
    from .reasoner import Reasoner
    from .sonic import SonicSession
    from .vehicle import VehicleLink

    vehicle = VehicleLink(cfg.ccu_ids, cfg.tool_timeout_s)
    reasoner = Reasoner(cfg.bedrock_region, cfg.reasoner_model_id, cfg.reasoner_fallback_model_id)
    creds = Boto3CredentialsResolver()
    tool_config = specs.sonic_tool_config()

    def sonic_factory(handler, system_prompt):
        return SonicSession(handler, region=cfg.bedrock_region, model_id=cfg.sonic_model_id, voice_id=cfg.sonic_voice_id, system_prompt=system_prompt, tool_config=tool_config, credentials_resolver=creds)

    phones = PhoneHub(vehicle=vehicle, reasoner=reasoner, sonic_factory=sonic_factory, max_sessions=cfg.max_phone_sessions, session_max_s=cfg.session_max_s)
    return vehicle, phones


async def amain(cfg: Config) -> None:
    from .kvs_signaling import SignalingClient

    if not cfg.voice_channel_arn or not cfg.vehicle_channel_arn:
        raise SystemExit("VDVC_VOICE_CHANNEL_ARN and VDVC_VEHICLE_CHANNEL_ARN must be set")
    vehicle, phones = build(cfg)
    log.info(
        "VDVC gateway %s | KVS %s | Nova Sonic %s in %s | reasoner %s (fallback %s) | vehicles %s",
        __version__, cfg.region, cfg.sonic_model_id, cfg.bedrock_region, cfg.reasoner_model_id, cfg.reasoner_fallback_model_id, ",".join(cfg.ccu_ids),
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    tasks = [
        asyncio.ensure_future(run_master(SignalingClient(cfg.vehicle_channel_arn, "MASTER", region=cfg.region), vehicle, "vehicle")),
        asyncio.ensure_future(run_master(SignalingClient(cfg.voice_channel_arn, "MASTER", region=cfg.region), phones, "voice")),
    ]
    await stop.wait()
    log.info("shutting down")
    for t in tasks:
        t.cancel()
    await phones.close()
    await vehicle.close()


async def selftest(cfg: Config) -> int:
    """Talks to Nova 2 Sonic with a typed sentence and to the reasoner. Exit code 0 = both fine."""
    from .creds import Boto3CredentialsResolver
    from .reasoner import Reasoner
    from .sonic import SonicSession

    class H:
        def __init__(self):
            self.audio = 0
            self.texts: list[str] = []
            self.tools: list[str] = []
            self.done = asyncio.Event()
            self.error = None

        async def on_audio(self, pcm):
            self.audio += len(pcm)

        async def on_transcript(self, role, text, final):
            self.texts.append(f"{role}: {text}")

        async def on_tool_use(self, tid, name, args):
            self.tools.append(name)
            await s.send_tool_result(tid, {"status": "ok", "message": "Current settings: Balance 5, Brake balance 6, Steering response 7, Traction control 4, ESP stabilization 2.", "levels": {}})

        async def on_interrupted(self):
            pass

        async def on_closed(self, error):
            self.error = error
            self.done.set()

    ok = True
    h = H()
    s = SonicSession(h, region=cfg.bedrock_region, model_id=cfg.sonic_model_id, voice_id=cfg.sonic_voice_id, system_prompt=specs.system_prompt(), tool_config=specs.sonic_tool_config(), credentials_resolver=Boto3CredentialsResolver())
    print(f"Nova Sonic: {cfg.sonic_model_id} in {cfg.bedrock_region} ...")
    try:
        await s.start()
        silence = b"\x00" * 1024
        for _ in range(30):  # ~1 s of silence, then a typed question
            await s.send_audio(silence)
            await asyncio.sleep(0.032)
        await s.send_text("What are my current settings?")
        for _ in range(250):  # stream silence while waiting for the answer (up to ~8 s)
            await s.send_audio(silence)
            await asyncio.sleep(0.032)
            if h.audio > 48000 and h.texts:
                break
        await s.close()
        print("  transcripts:", *h.texts[-3:], sep="\n    ")
        print(f"  tools called: {h.tools or 'none'} | audio received: {h.audio / 48000:.1f} s")
        if h.audio == 0:
            ok = False
            print("  FAIL: no audio from Nova Sonic", h.error or "")
    except Exception as exc:  # noqa: BLE001
        ok = False
        print(f"  FAIL: {type(exc).__name__}: {exc}")
    r = Reasoner(cfg.bedrock_region, cfg.reasoner_model_id, cfg.reasoner_fallback_model_id)
    print(f"Reasoner: {cfg.reasoner_model_id} (fallback {cfg.reasoner_fallback_model_id}) ...")
    out = await r.ask("The car understeers in slow corners on a dry track.", "dry track", {"levels": {"balance": 5, "brake_balance": 6, "steering_response": 7, "traction_control": 4, "esp_stabilization": 2}})
    print("  ", out)
    if out.get("status") != "ok":
        ok = False
    elif out.get("model") != cfg.reasoner_model_id:
        print("  NOTE: Claude Sonnet is not usable yet, the fallback model answered (see docs/setup-guide.md, 'Enable Claude Sonnet').")
    print("SELFTEST", "OK" if ok else "FAILED")
    return 0 if ok else 1


def main() -> None:
    ap = argparse.ArgumentParser(prog="vdvc_gateway")
    ap.add_argument("--kvs", action="store_true", help="run as KVS WebRTC master (default)")
    ap.add_argument("--selftest", action="store_true", help="check Nova Sonic and the reasoner, then exit")
    args = ap.parse_args()
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("aioice", "aiortc", "botocore", "websockets"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    cfg = Config.from_env()
    if args.selftest:
        raise SystemExit(asyncio.run(selftest(cfg)))
    asyncio.run(amain(cfg))


if __name__ == "__main__":
    main()
