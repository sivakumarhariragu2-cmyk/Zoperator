/**
 * Utilities for normalizing browser/Electron MediaRecorder audio into a
 * universally accepted 16 kHz mono 16-bit PCM WAV file before uploading
 * to speech-to-text providers (Sarvam, Gemini, Groq Whisper).
 */

const TARGET_SAMPLE_RATE = 16000;
const MIN_DURATION_SECONDS = 0.25;

export interface PreparedAudioUpload {
  blob: Blob;
  durationSec: number | null;
  converted: boolean;
}

function writeAscii(view: DataView, offset: number, text: string): void {
  for (let i = 0; i < text.length; i += 1) {
    view.setUint8(offset + i, text.charCodeAt(i));
  }
}

export function encodePcmWav(samples: Float32Array, sampleRate: number): Blob {
  const numSamples = samples.length;
  const buffer = new ArrayBuffer(44 + numSamples * 2);
  const view = new DataView(buffer);

  writeAscii(view, 0, 'RIFF');
  view.setUint32(4, 36 + numSamples * 2, true);
  writeAscii(view, 8, 'WAVE');
  writeAscii(view, 12, 'fmt ');
  view.setUint32(16, 16, true); // PCM fmt chunk size
  view.setUint16(20, 1, true); // AudioFormat = PCM
  view.setUint16(22, 1, true); // NumChannels = 1 (mono)
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true); // ByteRate
  view.setUint16(32, 2, true); // BlockAlign
  view.setUint16(34, 16, true); // BitsPerSample
  writeAscii(view, 36, 'data');
  view.setUint32(40, numSamples * 2, true);

  let offset = 44;
  for (let i = 0; i < numSamples; i += 1) {
    const clamped = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff, true);
    offset += 2;
  }

  return new Blob([buffer], { type: 'audio/wav' });
}

function mixToMono(audioBuffer: AudioBuffer): Float32Array {
  const channels = audioBuffer.numberOfChannels;
  const length = audioBuffer.length;
  if (channels <= 1) {
    return audioBuffer.getChannelData(0);
  }
  const mono = new Float32Array(length);
  for (let ch = 0; ch < channels; ch += 1) {
    const data = audioBuffer.getChannelData(ch);
    for (let i = 0; i < length; i += 1) {
      mono[i] += data[i] / channels;
    }
  }
  return mono;
}

function linearResample(
  samples: Float32Array,
  fromRate: number,
  toRate: number
): Float32Array {
  if (fromRate === toRate) {
    return samples;
  }
  const ratio = fromRate / toRate;
  const outLength = Math.max(1, Math.round(samples.length / ratio));
  const out = new Float32Array(outLength);
  for (let i = 0; i < outLength; i += 1) {
    const srcPos = i * ratio;
    const idx = Math.floor(srcPos);
    const frac = srcPos - idx;
    const s0 = samples[Math.min(idx, samples.length - 1)];
    const s1 = samples[Math.min(idx + 1, samples.length - 1)];
    out[i] = s0 + (s1 - s0) * frac;
  }
  return out;
}

export interface PcmWavCaptureSession {
  stop: () => Promise<Blob>;
  cancel: () => void;
}

function mergeFloat32Chunks(chunks: Float32Array[]): Float32Array {
  let total = 0;
  for (const chunk of chunks) {
    total += chunk.length;
  }
  const out = new Float32Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    out.set(chunk, offset);
    offset += chunk.length;
  }
  return out;
}

function validateAndEncodeMonoWav(
  mono: Float32Array,
  sampleRate: number
): { blob: Blob; durationSec: number } {
  const durationSec = sampleRate > 0 ? mono.length / sampleRate : 0;
  if (mono.length === 0 || durationSec < MIN_DURATION_SECONDS) {
    throw new Error(
      'Recording is too short. Please hold the microphone and speak clearly.'
    );
  }
  let peak = 0;
  for (let i = 0; i < mono.length; i += 1) {
    const abs = Math.abs(mono[i]);
    if (abs > peak) peak = abs;
  }
  if (peak < 0.001) {
    throw new Error(
      'No speech detected (recording appears silent). Check your microphone.'
    );
  }
  const resampled = linearResample(mono, sampleRate, TARGET_SAMPLE_RATE);
  return {
    blob: encodePcmWav(resampled, TARGET_SAMPLE_RATE),
    durationSec,
  };
}

/**
 * Capture raw microphone PCM directly via Web Audio API and encode to a
 * 16 kHz mono 16-bit PCM WAV blob on stop(). Returns null if Web Audio
 * capture is unavailable so caller can fall back to MediaRecorder.
 */
export function startPcmWavCapture(
  stream: MediaStream
): PcmWavCaptureSession | null {
  if (typeof window === 'undefined') return null;

  const AudioCtx =
    window.AudioContext ||
    (window as unknown as { webkitAudioContext?: typeof AudioContext })
      .webkitAudioContext;

  if (!AudioCtx) return null;

  let ctx: AudioContext | null = null;
  try {
    ctx = new AudioCtx();
    if (
      typeof ctx.createMediaStreamSource !== 'function' ||
      typeof ctx.createScriptProcessor !== 'function'
    ) {
      void ctx.close().catch(() => {});
      return null;
    }

    const source = ctx.createMediaStreamSource(stream);
    const processor = ctx.createScriptProcessor(4096, 1, 1);
    const sinkGain = ctx.createGain();
    sinkGain.gain.value = 0;

    const chunks: Float32Array[] = [];
    let closed = false;

    processor.onaudioprocess = (event: AudioProcessingEvent) => {
      if (closed) return;
      const input = event.inputBuffer.getChannelData(0);
      if (input && input.length > 0) {
        chunks.push(new Float32Array(input));
      }
    };

    source.connect(processor);
    processor.connect(sinkGain);
    sinkGain.connect(ctx.destination);

    if (ctx.state === 'suspended' && typeof ctx.resume === 'function') {
      void ctx.resume().catch(() => {});
    }

    const sampleRate = ctx.sampleRate || 48000;

    const cleanup = async () => {
      if (closed) return;
      closed = true;
      try {
        processor.onaudioprocess = null;
        source.disconnect();
        processor.disconnect();
        sinkGain.disconnect();
      } catch {
        // Ignore disconnect errors on already-closed graph
      }
      try {
        await ctx?.close();
      } catch {
        // Ignore close errors
      }
    };

    return {
      stop: async () => {
        await cleanup();
        const merged = mergeFloat32Chunks(chunks);
        return validateAndEncodeMonoWav(merged, sampleRate).blob;
      },
      cancel: () => {
        chunks.length = 0;
        void cleanup();
      },
    };
  } catch {
    if (ctx) {
      void ctx.close().catch(() => {});
    }
    return null;
  }
}

/**
 * Decode browser/Electron MediaRecorder audio (e.g. audio/webm;codecs=opus)
 * and convert to 16 kHz mono PCM WAV so Groq Whisper, Sarvam, and Gemini all
 * receive a clean, standard media container. Falls back to the original blob
 * only when Web Audio APIs are unavailable (such as in headless unit tests);
 * when AudioContext is present and decoding fails, throws a clear error
 * instead of silently uploading an invalid WebM stream.
 */
export async function prepareVoiceUploadBlob(
  blob: Blob
): Promise<PreparedAudioUpload> {
  if (blob.type === 'audio/wav' && blob.size >= 44) {
    return { blob, durationSec: null, converted: false };
  }

  if (typeof window === 'undefined' || typeof blob.arrayBuffer !== 'function') {
    return { blob, durationSec: null, converted: false };
  }

  const AudioCtx =
    window.AudioContext ||
    (window as unknown as { webkitAudioContext?: typeof AudioContext })
      .webkitAudioContext;

  if (!AudioCtx) {
    return { blob, durationSec: null, converted: false };
  }

  const ctx = new AudioCtx();
  try {
    const rawBuffer = await blob.arrayBuffer();
    const decoded = await ctx.decodeAudioData(rawBuffer.slice(0));
    if (!decoded || decoded.duration < MIN_DURATION_SECONDS || decoded.length === 0) {
      throw new Error(
        'Recording is too short. Please hold the microphone and speak clearly.'
      );
    }

    const mono = mixToMono(decoded);
    const { blob: wavBlob, durationSec } = validateAndEncodeMonoWav(
      mono,
      decoded.sampleRate
    );
    return {
      blob: wavBlob,
      durationSec,
      converted: true,
    };
  } catch (err) {
    if (
      err instanceof Error &&
      (err.message.includes('too short') || err.message.includes('silent'))
    ) {
      throw err;
    }
    throw new Error(
      'Audio recording could not be decoded into valid audio. Please record again.'
    );
  } finally {
    void ctx.close().catch(() => {});
  }
}
