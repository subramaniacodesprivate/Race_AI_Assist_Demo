import { StartStreamTranscriptionCommand, TranscribeStreamingClient, type LanguageCode } from "@aws-sdk/client-transcribe-streaming";
import { fetchAuthSession } from "aws-amplify/auth";
import { getConfig } from "./config";

/** Async queue that turns pushed audio chunks into the AsyncIterable Transcribe expects. */
class ChunkQueue implements AsyncIterable<{ AudioEvent: { AudioChunk: Uint8Array } }> {
  private items: Uint8Array[] = [];
  private waiters: ((v: IteratorResult<{ AudioEvent: { AudioChunk: Uint8Array } }>) => void)[] = [];
  private closed = false;

  push(chunk: Uint8Array) {
    if (this.closed) return;
    const w = this.waiters.shift();
    if (w) w({ value: { AudioEvent: { AudioChunk: chunk } }, done: false });
    else this.items.push(chunk);
  }

  close() {
    this.closed = true;
    for (const w of this.waiters.splice(0)) w({ value: undefined, done: true });
  }

  [Symbol.asyncIterator]() {
    return {
      next: (): Promise<IteratorResult<{ AudioEvent: { AudioChunk: Uint8Array } }>> => {
        const item = this.items.shift();
        if (item) return Promise.resolve({ value: { AudioEvent: { AudioChunk: item } }, done: false });
        if (this.closed) return Promise.resolve({ value: undefined, done: true });
        return new Promise((resolve) => this.waiters.push(resolve));
      },
    };
  }
}

export interface ListenCallbacks {
  onPartial: (text: string) => void;
  onLevel: (rms: number) => void;
}

export interface ListenSession {
  /** Resolves with the final transcript ("" if nothing was recognised). */
  result: Promise<string>;
  stop: () => void;
}

/**
 * Streams the microphone to Amazon Transcribe (WebSocket, SigV4 with temporary
 * Cognito Identity Pool credentials) and resolves with the first final utterance.
 */
export function listen(cb: ListenCallbacks, maxMs = 8000): ListenSession {
  const cfg = getConfig();
  const queue = new ChunkQueue();
  let stopFn: () => void = () => queue.close();

  const result = (async () => {
    const media = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
    const ctx = new AudioContext();
    await ctx.audioWorklet.addModule("/pcm-worklet.js");
    const source = ctx.createMediaStreamSource(media);
    const node = new AudioWorkletNode(ctx, "pcm-downsampler");
    node.port.onmessage = (e: MessageEvent<{ pcm: ArrayBuffer; rms: number }>) => {
      queue.push(new Uint8Array(e.data.pcm));
      cb.onLevel(e.data.rms);
    };
    source.connect(node);

    let finished = false;
    const cleanup = () => {
      if (finished) return;
      finished = true;
      queue.close();
      source.disconnect();
      node.disconnect();
      media.getTracks().forEach((t) => t.stop());
      void ctx.close();
    };
    stopFn = cleanup;
    const timer = window.setTimeout(cleanup, maxMs);

    const client = new TranscribeStreamingClient({
      region: cfg.region,
      credentials: async () => {
        const s = await fetchAuthSession();
        if (!s.credentials) throw new Error("no AWS credentials from Cognito Identity Pool");
        return s.credentials;
      },
    });

    let finalText = "";
    let partial = "";
    try {
      const resp = await client.send(
        new StartStreamTranscriptionCommand({
          LanguageCode: cfg.languageCode as LanguageCode,
          MediaEncoding: "pcm",
          MediaSampleRateHertz: 16000,
          AudioStream: queue,
        }),
      );
      for await (const ev of resp.TranscriptResultStream ?? []) {
        for (const r of ev.TranscriptEvent?.Transcript?.Results ?? []) {
          const text = r.Alternatives?.[0]?.Transcript ?? "";
          if (r.IsPartial) {
            partial = text;
            cb.onPartial(text);
          } else if (text) {
            finalText = text;
            cb.onPartial(text);
            cleanup(); // single utterance: stop after the first final segment
          }
        }
      }
    } finally {
      window.clearTimeout(timer);
      cleanup();
    }
    return (finalText || partial).trim();
  })();

  return { result, stop: () => stopFn() };
}
