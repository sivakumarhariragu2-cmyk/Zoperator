import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  CheckCircle2,
  Loader2,
  Mic,
  MicOff,
  Play,
  RotateCcw,
  Sparkles,
  Square,
  Trash2,
  Volume2,
  X,
} from 'lucide-react';
import { apiClient } from '../../services/api';
import {
  prepareVoiceUploadBlob,
  startPcmWavCapture,
  type PcmWavCaptureSession,
} from './audioUtils';
import type {
  TaskRun,
  VoiceLanguageOption,
  VoiceStatusResponse,
} from '../../types/zoperator';
import { StatusBadge } from '../ui/StatusBadge';

type VoiceStage =
  | 'off'
  | 'ready'
  | 'listening'
  | 'transcribing'
  | 'review';

const DEFAULT_LANGUAGES: VoiceLanguageOption[] = [
  { code: 'ta-en', label: 'Tanglish (Tamil + English)', nativeLabel: 'தமிழ் + English', supportsCodeMix: true },
  { code: 'ta-IN', label: 'Tamil', nativeLabel: 'தமிழ்', supportsCodeMix: true },
  { code: 'en-IN', label: 'English', nativeLabel: 'English', supportsCodeMix: false },
  { code: 'hi-IN', label: 'Hindi', nativeLabel: 'हिन्दी', supportsCodeMix: true },
  { code: 'te-IN', label: 'Telugu', nativeLabel: 'తెలుగు', supportsCodeMix: true },
  { code: 'ml-IN', label: 'Malayalam', nativeLabel: 'മലയാളം', supportsCodeMix: true },
  { code: 'kn-IN', label: 'Kannada', nativeLabel: 'ಕನ್ನಡ', supportsCodeMix: true },
  { code: 'auto', label: 'Auto-Detect', nativeLabel: 'Auto', supportsCodeMix: true },
];

function formatSeconds(sec: number): string {
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

function mapMicError(err: unknown): string {
  if (err instanceof DOMException) {
    if (err.name === 'NotAllowedError' || err.name === 'PermissionDeniedError') {
      return 'Microphone permission was denied. Allow microphone access in your browser site settings and try again.';
    }
    if (err.name === 'NotFoundError' || err.name === 'DevicesNotFoundError') {
      return 'No microphone device was detected. Connect a microphone and try again.';
    }
    if (err.name === 'NotReadableError') {
      return 'Microphone is currently in use by another application.';
    }
  }
  return err instanceof Error ? err.message : 'Unable to access microphone.';
}

interface ZVoicePanelProps {
  isBackendConnected: boolean;
  activeTask: TaskRun | null;
  onStartTask: (finalInstruction: string) => Promise<void>;
}

export const ZVoicePanel: React.FC<ZVoicePanelProps> = ({
  isBackendConnected,
  activeTask,
  onStartTask,
}) => {
  const [voiceEnabled, setVoiceEnabled] = useState(false);
  const [stage, setStage] = useState<VoiceStage>('off');
  const [voiceStatus, setVoiceStatus] = useState<VoiceStatusResponse | null>(null);
  const [language, setLanguage] = useState<string>('ta-en');
  const [transcript, setTranscript] = useState<string>('');
  const [extraDetails, setExtraDetails] = useState<string>('');
  const [elapsedSec, setElapsedSec] = useState<number>(0);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [lastMeta, setLastMeta] = useState<{
    provider: string;
    model: string;
    durationMs: number;
    detectedLanguage?: string | null;
    warnings?: string[];
  } | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [hasSubmittedTask, setHasSubmittedTask] = useState(false);

  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const pcmCaptureRef = useRef<PcmWavCaptureSession | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<BlobPart[]>([]);
  const timerRef = useRef<number | null>(null);
  const submitLockRef = useRef<boolean>(false);
  const cancelledRef = useRef<boolean>(false);

  const languages = useMemo(
    () =>
      voiceStatus?.supportedLanguages && voiceStatus.supportedLanguages.length > 0
        ? voiceStatus.supportedLanguages
        : DEFAULT_LANGUAGES,
    [voiceStatus]
  );

  useEffect(() => {
    if (!voiceEnabled || !isBackendConnected) return;
    let active = true;
    void apiClient
      .getVoiceStatus()
      .then((res) => {
        if (active) setVoiceStatus(res);
      })
      .catch(() => {
        // Keep default language list if status endpoint is unreachable
      });
    return () => {
      active = false;
    };
  }, [voiceEnabled, isBackendConnected]);

  const stopMediaTracks = () => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }
    mediaRecorderRef.current = null;
  };

  useEffect(() => {
    return () => {
      cancelledRef.current = true;
      stopMediaTracks();
    };
  }, []);

  const toggleVoiceAssistant = () => {
    if (voiceEnabled) {
      cancelledRef.current = true;
      if (pcmCaptureRef.current) {
        pcmCaptureRef.current.cancel();
        pcmCaptureRef.current = null;
      }
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
        mediaRecorderRef.current.stop();
      }
      stopMediaTracks();
      setVoiceEnabled(false);
      setStage('off');
      setErrorMsg(null);
    } else {
      cancelledRef.current = false;
      setVoiceEnabled(true);
      setStage(transcript.trim() ? 'review' : 'ready');
      setErrorMsg(null);
    }
  };

  const transcribeBlob = async (blob: Blob) => {
    if (blob.size < 100) {
      setErrorMsg('No audio was captured. Please hold the microphone and speak clearly.');
      setStage(transcript.trim() ? 'review' : 'ready');
      return;
    }
    setStage('transcribing');
    setErrorMsg(null);
    try {
      const prepared = await prepareVoiceUploadBlob(blob);
      const result = await apiClient.transcribeVoice(prepared.blob, language);
      setTranscript(result.transcript);
      setLastMeta({
        provider: result.provider,
        model: result.model,
        durationMs: result.durationMs,
        detectedLanguage: result.detectedLanguage,
        warnings: result.warnings,
      });
      setStage('review');
    } catch (err) {
      setErrorMsg(
        err instanceof Error
          ? err.message
          : 'Speech transcription failed. Your existing text was preserved.'
      );
      setStage(transcript.trim() ? 'review' : 'ready');
    }
  };

  const startRecording = async () => {
    if (!voiceEnabled || stage === 'listening' || stage === 'transcribing') return;
    setErrorMsg(null);

    if (
      typeof navigator === 'undefined' ||
      !navigator.mediaDevices ||
      typeof navigator.mediaDevices.getUserMedia !== 'function'
    ) {
      setErrorMsg(
        'Audio recording is not supported in this browser. Use a modern Chromium/Chrome browser.'
      );
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      chunksRef.current = [];
      cancelledRef.current = false;

      const pcmSession = startPcmWavCapture(stream);
      if (pcmSession) {
        pcmCaptureRef.current = pcmSession;
      } else {
        if (typeof MediaRecorder === 'undefined') {
          stopMediaTracks();
          setErrorMsg(
            'Audio recording is not supported in this browser. Use a modern Chromium/Chrome browser.'
          );
          return;
        }
        const preferredMime = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
          ? 'audio/webm;codecs=opus'
          : MediaRecorder.isTypeSupported('audio/webm')
          ? 'audio/webm'
          : '';
        const recorder = preferredMime
          ? new MediaRecorder(stream, { mimeType: preferredMime })
          : new MediaRecorder(stream);

        recorder.ondataavailable = (ev: BlobEvent) => {
          if (ev.data && ev.data.size > 0) {
            chunksRef.current.push(ev.data);
          }
        };

        recorder.onstop = () => {
          const mimeType = recorder.mimeType || 'audio/webm';
          const chunks = chunksRef.current;
          chunksRef.current = [];
          stopMediaTracks();
          if (cancelledRef.current) return;
          const audioBlob = new Blob(chunks, { type: mimeType });
          void transcribeBlob(audioBlob);
        };

        mediaRecorderRef.current = recorder;
        recorder.start(250);
      }

      setElapsedSec(0);
      setStage('listening');

      timerRef.current = window.setInterval(() => {
        setElapsedSec((prev) => {
          if (prev + 1 >= 60) {
            // Auto-stop at 60s to keep payload bounded
            void stopRecording();
          }
          return prev + 1;
        });
      }, 1000);
    } catch (err) {
      if (pcmCaptureRef.current) {
        pcmCaptureRef.current.cancel();
        pcmCaptureRef.current = null;
      }
      stopMediaTracks();
      setErrorMsg(mapMicError(err));
      setStage(transcript.trim() ? 'review' : 'ready');
    }
  };

  const stopRecording = async () => {
    if (pcmCaptureRef.current) {
      const session = pcmCaptureRef.current;
      pcmCaptureRef.current = null;
      stopMediaTracks();
      try {
        const wavBlob = await session.stop();
        if (!cancelledRef.current) {
          void transcribeBlob(wavBlob);
        }
      } catch (err) {
        setErrorMsg(
          err instanceof Error
            ? err.message
            : 'Recording failed validation. Please record again.'
        );
        setStage(transcript.trim() ? 'review' : 'ready');
      }
      return;
    }

    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
      mediaRecorderRef.current.stop();
    } else {
      stopMediaTracks();
      setStage(transcript.trim() ? 'review' : 'ready');
    }
  };

  const cancelRecording = () => {
    cancelledRef.current = true;
    chunksRef.current = [];
    if (pcmCaptureRef.current) {
      pcmCaptureRef.current.cancel();
      pcmCaptureRef.current = null;
    }
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== 'inactive') {
      mediaRecorderRef.current.stop();
    }
    stopMediaTracks();
    setElapsedSec(0);
    setErrorMsg(null);
    setStage(transcript.trim() ? 'review' : 'ready');
  };

  const handleClear = () => {
    setTranscript('');
    setExtraDetails('');
    setErrorMsg(null);
    setLastMeta(null);
    setHasSubmittedTask(false);
    setStage(voiceEnabled ? 'ready' : 'off');
  };

  const finalInstruction = useMemo(() => {
    const main = transcript.trim();
    const extra = extraDetails.trim();
    if (main && extra) return `${main}\n\nAdditional details: ${extra}`;
    return main || extra;
  }, [transcript, extraDetails]);

  const handleStartTaskClick = async () => {
    if (!finalInstruction || submitLockRef.current || isSubmitting) return;
    submitLockRef.current = true;
    setIsSubmitting(true);
    setErrorMsg(null);
    try {
      await onStartTask(finalInstruction);
      setHasSubmittedTask(true);
    } catch (err) {
      setErrorMsg(
        err instanceof Error
          ? err.message
          : 'Failed to submit task. Your edited instruction has been preserved.'
      );
    } finally {
      setIsSubmitting(false);
      submitLockRef.current = false;
    }
  };

  const trackedTask = hasSubmittedTask ? activeTask : null;

  const activeProviderInfo = voiceStatus?.providers.find(
    (p) => p.provider === voiceStatus.activeProvider
  );

  return (
    <div className="mt-4 rounded-2xl border border-emerald-500/20 bg-[#070a09] p-4">
      {/* Header Row with Voice Assistant ON/OFF toggle */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2.5">
          <div
            className={`flex h-8 w-8 items-center justify-center rounded-xl border ${
              voiceEnabled
                ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                : 'border-white/10 bg-white/[0.03] text-zinc-400'
            }`}
          >
            {voiceEnabled ? <Volume2 className="h-4 w-4" /> : <MicOff className="h-4 w-4" />}
          </div>
          <div>
            <div className="flex items-center gap-2">
              <span className="font-display text-sm font-semibold text-white">
                Z-Voice AI Assistant
              </span>
              <StatusBadge
                label={voiceEnabled ? 'VOICE ON' : 'VOICE OFF'}
                tone={voiceEnabled ? 'emerald' : 'neutral'}
                pulse={stage === 'listening'}
              />
            </div>
            <p className="text-[11px] text-zinc-400">
              Speak in Tamil, English, Tanglish, Hindi, Telugu, Malayalam, or Kannada. Edit before running.
            </p>
          </div>
        </div>

        <button
          type="button"
          role="switch"
          aria-checked={voiceEnabled}
          aria-label="Toggle Voice Assistant"
          onClick={toggleVoiceAssistant}
          className={`inline-flex items-center gap-2 rounded-xl border px-3.5 py-1.5 text-xs font-semibold transition-all ${
            voiceEnabled
              ? 'border-emerald-500/40 bg-emerald-500/20 text-emerald-200 hover:bg-emerald-500/30'
              : 'border-white/10 bg-white/[0.04] text-zinc-300 hover:bg-white/[0.08]'
          }`}
        >
          <span
            className={`h-2 w-2 rounded-full ${
              voiceEnabled ? 'bg-emerald-400' : 'bg-zinc-500'
            }`}
          />
          {voiceEnabled ? 'Turn Voice OFF' : 'Turn Voice ON'}
        </button>
      </div>

      {voiceEnabled && (
        <div className="mt-4 space-y-4 border-t border-white/[0.06] pt-4">
          {/* Workflow Step Indicator */}
          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
            {[
              { id: 'ready', label: '1. Voice ON' },
              { id: 'listening', label: '2. Listening' },
              { id: 'transcribing', label: '3. Transcription' },
              { id: 'review', label: '4. Edit & Start Task' },
            ].map((step) => {
              const isCurrent = stage === step.id;
              return (
                <span
                  key={step.id}
                  className={`rounded-lg border px-2.5 py-1 font-medium ${
                    isCurrent
                      ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200'
                      : 'border-white/[0.06] bg-white/[0.02] text-zinc-500'
                  }`}
                >
                  {step.label}
                </span>
              );
            })}
            {trackedTask && (
              <StatusBadge
                label={`Task: ${trackedTask.status.replace('_', ' ').toUpperCase()}`}
                tone={
                  trackedTask.status === 'completed'
                    ? 'emerald'
                    : trackedTask.status === 'failed'
                    ? 'rose'
                    : 'mint'
                }
                pulse={trackedTask.status === 'running' || trackedTask.status === 'planning'}
              />
            )}
          </div>

          {/* Language + Mic Controls */}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-center gap-2.5">
              <label className="text-[11px] font-medium text-zinc-400" htmlFor="zvoice-lang">
                Language:
              </label>
              <select
                id="zvoice-lang"
                aria-label="Voice Language"
                value={language}
                onChange={(e) => setLanguage(e.target.value)}
                disabled={stage === 'listening' || stage === 'transcribing'}
                className="rounded-xl border border-white/10 bg-black/50 px-3 py-1.5 text-xs text-zinc-100 focus:border-emerald-500/50 focus:outline-none disabled:opacity-50"
              >
                {languages.map((lang) => (
                  <option key={lang.code} value={lang.code}>
                    {lang.label} — {lang.nativeLabel}
                  </option>
                ))}
              </select>

              {activeProviderInfo ? (
                <span className="rounded-lg border border-emerald-500/20 bg-emerald-500/10 px-2.5 py-1 font-mono text-[10px] text-emerald-300">
                  {activeProviderInfo.displayName} ({activeProviderInfo.model})
                </span>
              ) : voiceStatus && !voiceStatus.ready ? (
                <span className="rounded-lg border border-amber-500/25 bg-amber-500/10 px-2.5 py-1 text-[10px] text-amber-200">
                  Speech provider unconfigured — set SARVAM_API_KEY, GEMINI_API_KEY, or GROQ_API_KEY
                </span>
              ) : null}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {stage === 'listening' ? (
                <>
                  <button
                    type="button"
                    onClick={cancelRecording}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-white/15 bg-white/[0.04] px-3.5 py-2 text-xs font-medium text-zinc-200 hover:bg-white/[0.09]"
                  >
                    <X className="h-3.5 w-3.5" />
                    Cancel
                  </button>
                  <button
                    type="button"
                    onClick={stopRecording}
                    className="inline-flex items-center gap-2 rounded-xl border border-rose-500/40 bg-rose-500/20 px-4 py-2 text-xs font-semibold text-rose-200 hover:bg-rose-500/30"
                  >
                    <Square className="h-3.5 w-3.5 fill-current" />
                    Stop & Transcribe ({formatSeconds(elapsedSec)})
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  onClick={() => void startRecording()}
                  disabled={stage === 'transcribing'}
                  className="inline-flex items-center gap-2 rounded-xl border border-emerald-500/40 bg-emerald-500/15 px-4 py-2 text-xs font-semibold text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-50"
                >
                  {stage === 'transcribing' ? (
                    <>
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      Transcribing…
                    </>
                  ) : transcript.trim() ? (
                    <>
                      <RotateCcw className="h-3.5 w-3.5" />
                      Re-record
                    </>
                  ) : (
                    <>
                      <Mic className="h-3.5 w-3.5" />
                      Start Listening
                    </>
                  )}
                </button>
              )}
            </div>
          </div>

          {/* Listening indicator */}
          {stage === 'listening' && (
            <div className="flex items-center gap-3 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2.5 text-xs text-emerald-200">
              <span className="h-2.5 w-2.5 animate-ping rounded-full bg-emerald-400" />
              <span>
                Listening in <strong>{languages.find((l) => l.code === language)?.label ?? language}</strong>… Speak your task clearly, then click <strong>Stop & Transcribe</strong>.
              </span>
            </div>
          )}

          {/* Error banner */}
          {errorMsg && (
            <div
              role="alert"
              className="flex items-start gap-2.5 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200"
            >
              <AlertCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
              <span>{errorMsg}</span>
            </div>
          )}

          {/* Editable Recognized Transcript + Extra Details */}
          <div className="space-y-3">
            <div>
              <div className="mb-1.5 flex items-center justify-between gap-2">
                <label
                  htmlFor="zvoice-transcript"
                  className="text-[11px] font-medium text-zinc-300"
                >
                  Recognized Instruction (Editable — speaking never auto-executes)
                </label>
                {lastMeta && (
                  <span className="font-mono text-[10px] text-zinc-500">
                    {lastMeta.provider} · {lastMeta.durationMs}ms
                    {lastMeta.detectedLanguage ? ` · ${lastMeta.detectedLanguage}` : ''}
                  </span>
                )}
              </div>
              <textarea
                id="zvoice-transcript"
                rows={2}
                value={transcript}
                onChange={(e) => {
                  setTranscript(e.target.value);
                  if (stage === 'ready' && e.target.value.trim()) {
                    setStage('review');
                  }
                }}
                placeholder="Your recognized Tamil / English / Tanglish speech will appear here. You can edit it before starting."
                className="w-full rounded-xl border border-white/10 bg-[#050706] px-3.5 py-2.5 text-sm text-white placeholder:text-zinc-500 focus:border-emerald-500/50 focus:outline-none"
              />
            </div>

            <div>
              <label
                htmlFor="zvoice-extra"
                className="mb-1.5 block text-[11px] font-medium text-zinc-400"
              >
                Extra Instructions (Optional)
              </label>
              <input
                id="zvoice-extra"
                type="text"
                value={extraDetails}
                onChange={(e) => setExtraDetails(e.target.value)}
                placeholder="e.g., Price under ₹60,000, use Chrome Extension, or ask before sending."
                className="w-full rounded-xl border border-white/10 bg-[#050706] px-3.5 py-2 text-xs text-white placeholder:text-zinc-500 focus:border-emerald-500/50 focus:outline-none"
              />
            </div>
          </div>

          {/* Action Buttons */}
          <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
            <div className="flex items-center gap-2 text-[11px] text-zinc-500">
              <Sparkles className="h-3.5 w-3.5 text-emerald-400" />
              <span>Uses existing Z-Operator planner, execution engine & approvals.</span>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={handleClear}
                disabled={stage === 'listening' || stage === 'transcribing' || (!transcript && !extraDetails)}
                className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 px-3 py-2 text-xs font-medium text-zinc-300 hover:bg-white/[0.05] disabled:opacity-40"
              >
                <Trash2 className="h-3.5 w-3.5" />
                Clear
              </button>

              <button
                type="button"
                onClick={() => void handleStartTaskClick()}
                disabled={!finalInstruction || isSubmitting || stage === 'listening' || stage === 'transcribing'}
                className="inline-flex items-center gap-2 rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 transition-all hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-40"
              >
                {isSubmitting ? (
                  <>
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    Starting Task…
                  </>
                ) : (
                  <>
                    <Play className="h-3.5 w-3.5 fill-current" />
                    Start Task
                  </>
                )}
              </button>
            </div>
          </div>

          {trackedTask && (
            <div className="flex items-center justify-between rounded-xl border border-white/[0.07] bg-black/40 px-3.5 py-2 text-xs text-zinc-300">
              <span className="flex items-center gap-2">
                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
                <span>
                  Submitted task <code className="font-mono text-emerald-300">{trackedTask.id}</code>
                </span>
              </span>
              <span className="text-[11px] text-zinc-400">
                Steps: {trackedTask.steps.filter((s) => s.status === 'completed').length}/
                {trackedTask.steps.length}
              </span>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
