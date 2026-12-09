// AudioWorklet: converts the microphone stream (usually 44.1/48 kHz float) to
// 16 kHz, 16-bit little-endian mono PCM chunks of ~100 ms for Amazon Transcribe.
class PcmDownsampler extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000; // sampleRate is a global in AudioWorkletGlobalScope
    this.acc = 0;
    this.accCount = 0;
    this.pos = 0;
    this.out = new Int16Array(1600); // 100 ms at 16 kHz
    this.outLen = 0;
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      this.acc += ch[i];
      this.accCount++;
      this.pos += 1;
      if (this.pos >= this.ratio) {
        this.pos -= this.ratio;
        const v = Math.max(-1, Math.min(1, this.acc / this.accCount));
        this.out[this.outLen++] = v < 0 ? v * 0x8000 : v * 0x7fff;
        this.acc = 0;
        this.accCount = 0;
        if (this.outLen === this.out.length) {
          let sumSq = 0;
          for (let k = 0; k < this.outLen; k++) sumSq += (this.out[k] / 0x8000) ** 2;
          const chunk = this.out.slice(0, this.outLen);
          this.port.postMessage({ pcm: chunk.buffer, rms: Math.sqrt(sumSq / this.outLen) }, [chunk.buffer]);
          this.outLen = 0;
        }
      }
    }
    return true;
  }
}

registerProcessor("pcm-downsampler", PcmDownsampler);
