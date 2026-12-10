"""Amazon Nova 2 Sonic speech-to-speech session (Bedrock InvokeModelWithBidirectionalStream).

Input events we send:   sessionStart, promptStart (voice, tools), SYSTEM text, one interactive
                        USER audio content (16 kHz LPCM, continuous), optional USER text,
                        TOOL results, then contentEnd / promptEnd / sessionEnd.
Output events we read:  contentStart (role, generation stage), textOutput (ASR transcript of the
                        driver and the assistant's text), audioOutput (24 kHz LPCM), toolUse,
                        contentEnd (stopReason incl. INTERRUPTED), completionEnd.

The event JSON is built by pure functions (``events``) so it can be unit-tested without AWS.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import uuid
from typing import Any, Protocol

log = logging.getLogger("sonic")


class SonicHandler(Protocol):
    async def on_audio(self, pcm24k: bytes) -> None: ...
    async def on_transcript(self, role: str, text: str, final: bool) -> None: ...
    async def on_tool_use(self, tool_use_id: str, name: str, args: dict) -> None: ...
    async def on_interrupted(self) -> None: ...
    async def on_closed(self, error: str | None) -> None: ...


class events:  # noqa: N801 - namespace of builders
    @staticmethod
    def session_start(max_tokens: int = 1024, top_p: float = 0.9, temperature: float = 0.7) -> dict:
        return {"event": {"sessionStart": {"inferenceConfiguration": {"maxTokens": max_tokens, "topP": top_p, "temperature": temperature}}}}

    @staticmethod
    def prompt_start(prompt: str, voice_id: str, tool_config: dict | None) -> dict:
        body: dict[str, Any] = {
            "promptName": prompt,
            "textOutputConfiguration": {"mediaType": "text/plain"},
            "audioOutputConfiguration": {
                "mediaType": "audio/lpcm",
                "sampleRateHertz": 24000,
                "sampleSizeBits": 16,
                "channelCount": 1,
                "voiceId": voice_id,
                "encoding": "base64",
                "audioType": "SPEECH",
            },
        }
        if tool_config and tool_config.get("tools"):
            body["toolUseOutputConfiguration"] = {"mediaType": "application/json"}
            body["toolConfiguration"] = tool_config
        return {"event": {"promptStart": body}}

    @staticmethod
    def text_content(prompt: str, content: str, role: str, interactive: bool) -> dict:
        return {
            "event": {
                "contentStart": {
                    "promptName": prompt,
                    "contentName": content,
                    "type": "TEXT",
                    "interactive": interactive,
                    "role": role,
                    "textInputConfiguration": {"mediaType": "text/plain"},
                }
            }
        }

    @staticmethod
    def text_input(prompt: str, content: str, text: str) -> dict:
        return {"event": {"textInput": {"promptName": prompt, "contentName": content, "content": text}}}

    @staticmethod
    def audio_content(prompt: str, content: str) -> dict:
        return {
            "event": {
                "contentStart": {
                    "promptName": prompt,
                    "contentName": content,
                    "type": "AUDIO",
                    "interactive": True,
                    "role": "USER",
                    "audioInputConfiguration": {
                        "mediaType": "audio/lpcm",
                        "sampleRateHertz": 16000,
                        "sampleSizeBits": 16,
                        "channelCount": 1,
                        "audioType": "SPEECH",
                        "encoding": "base64",
                    },
                }
            }
        }

    @staticmethod
    def audio_input(prompt: str, content: str, pcm16k: bytes) -> dict:
        return {"event": {"audioInput": {"promptName": prompt, "contentName": content, "content": base64.b64encode(pcm16k).decode()}}}

    @staticmethod
    def tool_result_start(prompt: str, content: str, tool_use_id: str) -> dict:
        return {
            "event": {
                "contentStart": {
                    "promptName": prompt,
                    "contentName": content,
                    "interactive": False,
                    "type": "TOOL",
                    "role": "TOOL",
                    "toolResultInputConfiguration": {"toolUseId": tool_use_id, "type": "TEXT", "textInputConfiguration": {"mediaType": "text/plain"}},
                }
            }
        }

    @staticmethod
    def tool_result(prompt: str, content: str, result: dict) -> dict:
        return {"event": {"toolResult": {"promptName": prompt, "contentName": content, "content": json.dumps(result)}}}

    @staticmethod
    def content_end(prompt: str, content: str) -> dict:
        return {"event": {"contentEnd": {"promptName": prompt, "contentName": content}}}

    @staticmethod
    def prompt_end(prompt: str) -> dict:
        return {"event": {"promptEnd": {"promptName": prompt}}}

    @staticmethod
    def session_end() -> dict:
        return {"event": {"sessionEnd": {}}}


class OutputParser:
    """Turns Nova Sonic output events into handler callbacks. Pure state machine (unit-tested)."""

    def __init__(self, handler: SonicHandler):
        self.h = handler
        self._roles: dict[str, tuple[str, str, str]] = {}  # contentId -> (role, type, stage)
        self.usage: dict = {}

    async def feed(self, ev: dict) -> None:
        e = ev.get("event", ev)
        if "contentStart" in e:
            cs = e["contentStart"]
            stage = "FINAL"
            with contextlib.suppress(Exception):
                stage = json.loads(cs.get("additionalModelFields") or "{}").get("generationStage", "FINAL")
            self._roles[str(cs.get("contentId", ""))] = (str(cs.get("role", "")), str(cs.get("type", "")), stage)
        elif "textOutput" in e:
            to = e["textOutput"]
            text = str(to.get("content", ""))
            role, _, stage = self._roles.get(str(to.get("contentId", "")), (str(to.get("role", "")), "TEXT", "FINAL"))
            role = str(to.get("role") or role)
            if text.strip().startswith("{") and "".join(text.split()) == '{"interrupted":true}':
                await self.h.on_interrupted()
                return
            # The assistant's SPECULATIVE text arrives before its audio, FINAL after; show FINAL only.
            if role == "USER" or stage == "FINAL":
                await self.h.on_transcript(role, text, True)
        elif "audioOutput" in e:
            await self.h.on_audio(base64.b64decode(e["audioOutput"].get("content", "")))
        elif "toolUse" in e:
            tu = e["toolUse"]
            try:
                args = json.loads(tu.get("content") or "{}")
            except ValueError:
                args = {}
            await self.h.on_tool_use(str(tu.get("toolUseId", "")), str(tu.get("toolName", "")), args if isinstance(args, dict) else {})
        elif "contentEnd" in e:
            ce = e["contentEnd"]
            self._roles.pop(str(ce.get("contentId", "")), None)
            if ce.get("stopReason") == "INTERRUPTED":
                await self.h.on_interrupted()
        elif "usageEvent" in e:
            self.usage = e["usageEvent"]


class SonicSession:
    def __init__(self, handler: SonicHandler, *, region: str, model_id: str, voice_id: str, system_prompt: str, tool_config: dict | None, credentials_resolver: Any):
        self.h = handler
        self.region = region
        self.model_id = model_id
        self.voice_id = voice_id
        self.system_prompt = system_prompt
        self.tool_config = tool_config
        self._creds = credentials_resolver
        self.prompt = f"p-{uuid.uuid4().hex[:8]}"
        self.audio_name = f"a-{uuid.uuid4().hex[:8]}"
        self._stream = None
        self._reader: asyncio.Task | None = None
        self._send_lock = asyncio.Lock()
        self._closed = False
        self.parser = OutputParser(handler)

    async def _client(self):
        from aws_sdk_bedrock_runtime.aio.client import AsyncBedrockRuntimeClient
        from aws_sdk_bedrock_runtime.aio.config import AsyncBedrockRuntimeConfig
        from smithy_http.aio.crt import AWSCRTHTTPClient

        cfg = await AsyncBedrockRuntimeConfig.resolve(region=self.region, aws_credentials_identity_resolver=self._creds, transport=AWSCRTHTTPClient())
        return AsyncBedrockRuntimeClient(config=cfg)

    async def send(self, event: dict) -> None:
        from aws_sdk_bedrock_runtime.models import BidirectionalInputPayloadPart, InvokeModelWithBidirectionalStreamInputChunk

        if self._stream is None or self._closed:
            return
        data = json.dumps(event).encode()
        async with self._send_lock:
            await self._stream.input_stream.send(InvokeModelWithBidirectionalStreamInputChunk(value=BidirectionalInputPayloadPart(bytes_=data)))

    async def start(self) -> None:
        from aws_sdk_bedrock_runtime.models import InvokeModelWithBidirectionalStreamOperationInput

        client = await self._client()
        self._stream = await client.invoke_model_with_bidirectional_stream(InvokeModelWithBidirectionalStreamOperationInput(model_id=self.model_id))
        sys_name = f"s-{uuid.uuid4().hex[:8]}"
        for ev in (
            events.session_start(),
            events.prompt_start(self.prompt, self.voice_id, self.tool_config),
            events.text_content(self.prompt, sys_name, "SYSTEM", False),
            events.text_input(self.prompt, sys_name, self.system_prompt),
            events.content_end(self.prompt, sys_name),
            events.audio_content(self.prompt, self.audio_name),
        ):
            await self.send(ev)
        self._reader = asyncio.ensure_future(self._read())
        log.info("Nova Sonic session started (%s in %s, voice %s)", self.model_id, self.region, self.voice_id)

    async def _read(self) -> None:
        error = None
        try:
            _, receiver = await self._stream.await_output()
            while True:
                chunk = await receiver.receive()
                if chunk is None:
                    break
                value = getattr(chunk, "value", None)
                data = getattr(value, "bytes_", None)
                if not data:
                    # modelled error events (ValidationException, ThrottlingException, ...)
                    error = f"{type(chunk).__name__}: {getattr(value, 'message', value)}"
                    log.warning("Nova Sonic stream error: %s", error)
                    break
                with contextlib.suppress(ValueError):
                    await self.parser.feed(json.loads(data))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            if not self._closed:
                error = f"{type(exc).__name__}: {exc}"
                log.warning("Nova Sonic stream ended: %s", error)
        finally:
            self._closed = True
            with contextlib.suppress(Exception):
                await self.h.on_closed(error)

    async def send_audio(self, pcm16k: bytes) -> None:
        await self.send(events.audio_input(self.prompt, self.audio_name, pcm16k))

    async def send_text(self, text: str) -> None:
        name = f"t-{uuid.uuid4().hex[:8]}"
        await self.send(events.text_content(self.prompt, name, "USER", True))
        await self.send(events.text_input(self.prompt, name, text))
        await self.send(events.content_end(self.prompt, name))

    async def send_tool_result(self, tool_use_id: str, result: dict) -> None:
        name = f"r-{uuid.uuid4().hex[:8]}"
        await self.send(events.tool_result_start(self.prompt, name, tool_use_id))
        await self.send(events.tool_result(self.prompt, name, result))
        await self.send(events.content_end(self.prompt, name))

    async def close(self) -> None:
        if self._stream is None:
            return
        if not self._closed:
            with contextlib.suppress(Exception):
                await self.send(events.content_end(self.prompt, self.audio_name))
                await self.send(events.prompt_end(self.prompt))
                await self.send(events.session_end())
        self._closed = True
        with contextlib.suppress(Exception):
            await self._stream.input_stream.close()
        if self._reader is not None:
            self._reader.cancel()
            with contextlib.suppress(BaseException):
                await self._reader
        self._stream = None
