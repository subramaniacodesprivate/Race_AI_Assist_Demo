"""Audio glue between WebRTC (Opus, 48 kHz) and Nova 2 Sonic (LPCM 16 kHz in, 24 kHz out)."""

from __future__ import annotations

import asyncio
import fractions
import time

import av
from aiortc import MediaStreamTrack

SONIC_IN_RATE = 16000
SONIC_OUT_RATE = 24000


class MicResampler:
    """WebRTC audio frames (any rate/layout) -> 16 kHz mono s16 chunks of ``chunk_ms``."""

    def __init__(self, chunk_ms: int = 32):
        self._r = av.AudioResampler(format="s16", layout="mono", rate=SONIC_IN_RATE)
        self._buf = bytearray()
        self._chunk = SONIC_IN_RATE * chunk_ms // 1000 * 2

    def push(self, frame: av.AudioFrame) -> list[bytes]:
        for f in self._r.resample(frame):
            self._buf += bytes(f.planes[0])[: f.samples * 2]
        out = []
        while len(self._buf) >= self._chunk:
            out.append(bytes(self._buf[: self._chunk]))
            del self._buf[: self._chunk]
        return out


class SpeakerTrack(MediaStreamTrack):
    """Outgoing WebRTC audio track fed with Nova Sonic's 24 kHz LPCM; silence when idle."""

    kind = "audio"

    def __init__(self, rate: int = SONIC_OUT_RATE, ptime: float = 0.02, max_buffer_s: float = 60.0):
        super().__init__()
        self.rate = rate
        self.samples = int(rate * ptime)
        self._buf = bytearray()
        self._max = int(rate * max_buffer_s) * 2
        self._start: float | None = None
        self._pts = 0

    def feed(self, pcm: bytes) -> None:
        self._buf += pcm
        if len(self._buf) > self._max:
            del self._buf[: len(self._buf) - self._max]

    def flush(self) -> None:
        """Barge-in: the driver interrupted, drop what has not been played yet."""
        self._buf.clear()

    @property
    def buffered_ms(self) -> int:
        return len(self._buf) // 2 * 1000 // self.rate

    async def recv(self) -> av.AudioFrame:
        if self.readyState != "live":
            from aiortc.mediastreams import MediaStreamError

            raise MediaStreamError
        if self._start is None:
            self._start = time.time()
        else:
            self._pts += self.samples
            wait = self._start + self._pts / self.rate - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
        need = self.samples * 2
        chunk = bytes(self._buf[:need])
        del self._buf[:need]
        if len(chunk) < need:
            chunk += b"\x00" * (need - len(chunk))
        frame = av.AudioFrame(format="s16", layout="mono", samples=self.samples)
        frame.planes[0].update(chunk)
        frame.sample_rate = self.rate
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, self.rate)
        return frame
