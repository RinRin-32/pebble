// Microphone tap for voice mode: 16 kHz mono blocks of 20 ms.
class PebbleMic extends AudioWorkletProcessor {
  constructor() {
    super();
    this.step = sampleRate / 16000;
    this.block = new Float32Array(320);
    this.filled = 0;
    this.sum = 0;
    this.count = 0;
    this.due = this.step;
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel) return true;
    for (let i = 0; i < channel.length; i++) {
      // Averaging each output sample's span doubles as the low-pass filter.
      this.sum += channel[i];
      this.count += 1;
      this.due -= 1;
      if (this.due > 0) continue;
      this.due += this.step;
      this.block[this.filled++] = this.sum / this.count;
      this.sum = 0;
      this.count = 0;
      if (this.filled === this.block.length) {
        this.port.postMessage(this.block.slice());
        this.filled = 0;
      }
    }
    return true;
  }
}

registerProcessor("pebble-mic", PebbleMic);
