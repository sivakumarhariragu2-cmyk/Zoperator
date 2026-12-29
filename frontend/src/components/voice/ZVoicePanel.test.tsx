import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { apiClient } from '../../services/api';
import type { TaskRun } from '../../types/zoperator';
import { ZVoicePanel } from './ZVoicePanel';
import { encodePcmWav, prepareVoiceUploadBlob } from './audioUtils';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function mockVoiceStatus() {
  vi.spyOn(apiClient, 'getVoiceStatus').mockResolvedValue({
    ready: true,
    activeProvider: 'sarvam',
    providers: [
      {
        provider: 'sarvam',
        displayName: 'Sarvam AI Saaras',
        configured: true,
        available: true,
        model: 'saaras:v4',
        description: 'Tamil & Tanglish STT',
        reason: null,
      },
    ],
    supportedLanguages: [
      { code: 'ta-en', label: 'Tanglish (Tamil + English)', nativeLabel: 'தமிழ் + English', supportsCodeMix: true },
      { code: 'ta-IN', label: 'Tamil', nativeLabel: 'தமிழ்', supportsCodeMix: true },
      { code: 'en-IN', label: 'English', nativeLabel: 'English', supportsCodeMix: false },
    ],
    maxAudioBytes: 15 * 1024 * 1024,
  });
}

function installFakeMediaRecorder(blobSize = 1024) {
  const stopTrack = vi.fn();
  const fakeStream = {
    getTracks: () => [{ stop: stopTrack }],
  } as unknown as MediaStream;

  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: {
      getUserMedia: vi.fn().mockResolvedValue(fakeStream),
    },
  });

  class FakeMediaRecorder {
    static isTypeSupported = () => true;
    state: 'inactive' | 'recording' = 'inactive';
    mimeType = 'audio/webm';
    ondataavailable: ((ev: { data: Blob }) => void) | null = null;
    onstop: (() => void) | null = null;

    start() {
      this.state = 'recording';
    }

    stop() {
      this.state = 'inactive';
      const payload = new Uint8Array(blobSize);
      this.ondataavailable?.({ data: new Blob([payload], { type: 'audio/webm' }) });
      this.onstop?.();
    }
  }

  vi.stubGlobal('MediaRecorder', FakeMediaRecorder);
  return { stopTrack };
}

describe('ZVoicePanel', () => {
  it('transcribes Tanglish speech without auto-executing, allows editing, and creates exactly one task on Start Task', async () => {
    mockVoiceStatus();
    installFakeMediaRecorder();

    const transcribeSpy = vi.spyOn(apiClient, 'transcribeVoice').mockResolvedValue({
      transcript: 'Amazon la Samsung S24 price check pannunga',
      languageCode: 'ta-en',
      detectedLanguage: 'ta-IN',
      provider: 'sarvam',
      model: 'saaras:v4',
      durationMs: 420,
      confidence: 0.94,
      warnings: [],
    });

    let resolveTask!: () => void;
    const onStartTask = vi.fn(
      () =>
        new Promise<void>((res) => {
          resolveTask = res;
        })
    );

    render(
      <ZVoicePanel
        isBackendConnected={true}
        activeTask={null}
        onStartTask={onStartTask}
      />
    );

    // 1. Turn Voice ON
    fireEvent.click(screen.getByRole('switch', { name: /toggle voice assistant/i }));
    expect(await screen.findByText('VOICE ON')).toBeInTheDocument();

    // 2. Start Listening -> Stop & Transcribe
    fireEvent.click(screen.getByRole('button', { name: /start listening/i }));
    const stopBtn = await screen.findByRole('button', { name: /stop & transcribe/i });
    fireEvent.click(stopBtn);

    await waitFor(() => {
      expect(transcribeSpy).toHaveBeenCalledTimes(1);
    });

    // Transcript is shown in editable box and task has NOT started automatically
    const transcriptInput = (await screen.findByLabelText(/recognized instruction/i)) as HTMLTextAreaElement;
    expect(transcriptInput.value).toBe('Amazon la Samsung S24 price check pannunga');
    expect(onStartTask).not.toHaveBeenCalled();

    // 3. Edit transcript and add extra instructions
    fireEvent.change(transcriptInput, {
      target: { value: 'Amazon India la Samsung S24 256GB price check pannunga' },
    });
    fireEvent.change(screen.getByLabelText(/extra instructions/i), {
      target: { value: 'Use Chrome Extension and verify stock.' },
    });

    // 4. Double-click Start Task -> only 1 task submitted
    const startBtn = screen.getByRole('button', { name: /start task/i });
    fireEvent.click(startBtn);
    fireEvent.click(startBtn);

    expect(onStartTask).toHaveBeenCalledTimes(1);
    expect(onStartTask).toHaveBeenCalledWith(
      'Amazon India la Samsung S24 256GB price check pannunga\n\nAdditional details: Use Chrome Extension and verify stock.'
    );

    resolveTask();

    await waitFor(() => {
      expect(onStartTask).toHaveBeenCalledTimes(1);
    });
  });

  it('handles microphone permission denial and preserves edited instructions on transcription failure', async () => {
    mockVoiceStatus();
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: {
        getUserMedia: vi
          .fn()
          .mockRejectedValue(new DOMException('Permission denied', 'NotAllowedError')),
      },
    });
    vi.stubGlobal('MediaRecorder', class {
      static isTypeSupported = () => true;
    });

    render(
      <ZVoicePanel
        isBackendConnected={true}
        activeTask={null}
        onStartTask={vi.fn().mockResolvedValue(undefined)}
      />
    );

    fireEvent.click(screen.getByRole('switch', { name: /toggle voice assistant/i }));

    const transcriptInput = (await screen.findByLabelText(/recognized instruction/i)) as HTMLTextAreaElement;
    fireEvent.change(transcriptInput, { target: { value: 'My edited Tamil instruction' } });

    fireEvent.click(screen.getByRole('button', { name: /re-record/i }));
    expect(await screen.findByRole('alert')).toHaveTextContent(/microphone permission was denied/i);
    expect(transcriptInput.value).toBe('My edited Tamil instruction');
  });

  it('cancels recording without calling transcribe, stops mic tracks, keeps Voice ON, and preserves edited text', async () => {
    mockVoiceStatus();
    const { stopTrack } = installFakeMediaRecorder();
    const transcribeSpy = vi.spyOn(apiClient, 'transcribeVoice');

    render(
      <ZVoicePanel
        isBackendConnected={true}
        activeTask={null}
        onStartTask={vi.fn().mockResolvedValue(undefined)}
      />
    );

    fireEvent.click(screen.getByRole('switch', { name: /toggle voice assistant/i }));
    const transcriptInput = (await screen.findByLabelText(/recognized instruction/i)) as HTMLTextAreaElement;
    fireEvent.change(transcriptInput, { target: { value: 'Existing edited instruction' } });

    fireEvent.click(screen.getByRole('button', { name: /re-record/i }));
    const cancelBtn = await screen.findByRole('button', { name: /^cancel$/i });
    expect(screen.getByRole('button', { name: /stop & transcribe/i })).toBeInTheDocument();

    fireEvent.click(cancelBtn);

    expect(stopTrack).toHaveBeenCalled();
    expect(transcribeSpy).not.toHaveBeenCalled();
    expect(screen.getByText('VOICE ON')).toBeInTheDocument();
    expect(transcriptInput.value).toBe('Existing edited instruction');
    expect(screen.getByRole('button', { name: /re-record/i })).toBeInTheDocument();
  });

  it('encodes valid 16kHz mono PCM WAV blobs and preserves fallback when AudioContext is unavailable', async () => {
    const samples = new Float32Array([0, 0.5, -0.5, 0.25]);
    const wavBlob = encodePcmWav(samples, 16000);
    expect(wavBlob.type).toBe('audio/wav');
    expect(wavBlob.size).toBe(44 + samples.length * 2);

    const bytes = new Uint8Array(await wavBlob.arrayBuffer());
    const riff = String.fromCharCode(...bytes.slice(0, 4));
    const wave = String.fromCharCode(...bytes.slice(8, 12));
    expect(riff).toBe('RIFF');
    expect(wave).toBe('WAVE');

    const rawWebm = new Blob([new Uint8Array(512)], { type: 'audio/webm;codecs=opus' });
    const prepared = await prepareVoiceUploadBlob(rawWebm);
    expect(prepared.blob).toBe(rawWebm);
    expect(prepared.converted).toBe(false);
  });

  it('rejects undecodable WebM blobs when AudioContext is available instead of silently uploading', async () => {
    class BrokenAudioContext {
      decodeAudioData = vi.fn().mockRejectedValue(new Error('EncodingError'));
      close = vi.fn().mockResolvedValue(undefined);
    }
    vi.stubGlobal('AudioContext', BrokenAudioContext);

    const rawWebm = new Blob([new Uint8Array(1024)], { type: 'audio/webm;codecs=opus' });
    await expect(prepareVoiceUploadBlob(rawWebm)).rejects.toThrow(
      /could not be decoded into valid audio/i
    );
  });
});
