import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  Database,
  KeyRound,
  Loader2,
  Lock,
  Play,
  RefreshCw,
  RotateCcw,
  Send,
  ShieldCheck,
  Square,
  Terminal,
  XCircle,
} from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import { ApiError, apiClient } from '../../services/api';
import type { BrowserSessionScreenshot, TaskLogsResponse, TaskRun } from '../../types/zoperator';
import { StructuredResultsPanel } from '../results/StructuredResultsPanel';
import { EmptyState } from '../ui/EmptyState';
import { GlassCard } from '../ui/GlassCard';
import { StatusBadge } from '../ui/StatusBadge';

function formatAssertionLabel(label: string): string {
  return label.replace(
    /\[[^\]]*\]\(\s*((?:https?|file):\/\/[^)\s]+)(?:\s+["'][^"']*["'])?\s*\)/gi,
    '$1'
  );
}

function isStatefulMidPlanUnsupported(task: TaskRun): boolean {
  const steps = task.plan?.ordered_steps ?? [];
  if (steps.some((s) => s.action_type.startsWith('excel_'))) {
    return true;
  }
  const promptLow = (task.prompt || '').toLowerCase();
  const targetLow = (task.targetUrl || '').toLowerCase();
  if (
    promptLow.includes('gmail') ||
    promptLow.includes('send email') ||
    promptLow.includes('send an email') ||
    task.structuredResults?.records?.[0]?.type === 'gmail_draft'
  ) {
    return true;
  }
  if (
    targetLow.includes('docs.google.com/forms') ||
    targetLow.includes('forms.gle') ||
    promptLow.includes('docs.google.com/forms') ||
    promptLow.includes('forms.gle') ||
    promptLow.includes('fill out the form') ||
    promptLow.includes('submit the form') ||
    task.structuredResults?.records?.[0]?.type === 'form_questions'
  ) {
    return true;
  }
  return false;
}

export const ExecutionVerificationView: React.FC = () => {
  const {
    tasks,
    busyTaskIds,
    activeTask,
    setActiveTaskId,
    setActiveSection,
    systemHealth,
    runTask,
    replayTaskStep,
    approveTask,
    checkTaskAuthStatus,
    screenshotSession,
    interactSession,
    cancelTask,
    pushToast,
    downloadGeneratedFile,
  } = useOperator();
  const [replayingStep, setReplayingStep] = useState<number | null>(null);
  const [stepReplayError, setStepReplayError] = useState<string | null>(null);
  const [logsOffset, setLogsOffset] = useState(0);
  const [logsData, setLogsData] = useState<TaskLogsResponse | null>(null);
  const [logsLoading, setLogsLoading] = useState(false);
  const [logsError, setLogsError] = useState<string | null>(null);
  const [loginScreenshot, setLoginScreenshot] = useState<BrowserSessionScreenshot | null>(null);
  const [loginPreviewLoading, setLoginPreviewLoading] = useState(false);
  const [loginInteracting, setLoginInteracting] = useState(false);
  const [loginChecking, setLoginChecking] = useState(false);
  const [loginInputText, setLoginInputText] = useState('');
  const [maskLoginInput, setMaskLoginInput] = useState(true);
  const [loginFeedback, setLoginFeedback] = useState<string | null>(null);

  const LOGS_PAGE_SIZE = 20;

  const isBusy = activeTask ? Boolean(busyTaskIds[activeTask.id]) : false;
  const isBackendConnected = systemHealth.status === 'connected';

  const loadTaskLogs = useCallback(
    async (taskId: string, pageOffset: number) => {
      setLogsLoading(true);
      setLogsError(null);
      try {
        const res = await apiClient.getTaskLogs(taskId, LOGS_PAGE_SIZE, pageOffset);
        setLogsData(res);
      } catch (err) {
        const msg =
          err instanceof ApiError
            ? err.detail || err.message
            : err instanceof Error
            ? err.message
            : 'Unable to load execution logs.';
        setLogsError(msg);
      } finally {
        setLogsLoading(false);
      }
    },
    []
  );

  useEffect(() => {
    setLogsOffset(0);
    setLogsData(null);
    setLogsError(null);
    if (!activeTask || activeTask.isPreview || !isBackendConnected) {
      return;
    }
    void loadTaskLogs(activeTask.id, 0);
  }, [activeTask?.id, activeTask?.isPreview, isBackendConnected, loadTaskLogs]);

  const handleRefreshLoginPreview = useCallback(async () => {
    if (!activeTask?.sessionId || !isBackendConnected) return;
    setLoginPreviewLoading(true);
    try {
      const shot = await screenshotSession(activeTask.sessionId);
      if (shot) {
        setLoginScreenshot(shot);
      }
    } finally {
      setLoginPreviewLoading(false);
    }
  }, [activeTask?.sessionId, isBackendConnected, screenshotSession]);

  const handleCheckAuthNow = useCallback(async () => {
    if (!activeTask || !isBackendConnected) return;
    setLoginChecking(true);
    try {
      const res = await checkTaskAuthStatus(activeTask.id);
      if (res) {
        setLoginFeedback(res.message);
        if (!res.resumed && activeTask.sessionId) {
          const shot = await screenshotSession(activeTask.sessionId);
          if (shot) setLoginScreenshot(shot);
        }
      }
    } finally {
      setLoginChecking(false);
    }
  }, [activeTask, checkTaskAuthStatus, isBackendConnected, screenshotSession]);

  useEffect(() => {
    setLoginScreenshot(null);
    setLoginFeedback(null);
    setLoginInputText('');
    if (
      !activeTask ||
      activeTask.status !== 'login_required' ||
      activeTask.isPreview ||
      !isBackendConnected
    ) {
      return;
    }

    if (activeTask.sessionId) {
      void handleRefreshLoginPreview();
    }

    let inFlight = false;
    const timer = window.setInterval(() => {
      if (inFlight) return;
      inFlight = true;
      void checkTaskAuthStatus(activeTask.id)
        .then((res) => {
          if (res && !res.resumed) {
            setLoginFeedback(res.message);
            if (activeTask.sessionId) {
              void screenshotSession(activeTask.sessionId).then((shot) => {
                if (shot) setLoginScreenshot(shot);
              });
            }
          }
        })
        .finally(() => {
          inFlight = false;
        });
    }, 3000);

    return () => window.clearInterval(timer);
  }, [
    activeTask?.id,
    activeTask?.status,
    activeTask?.sessionId,
    activeTask?.isPreview,
    isBackendConnected,
    checkTaskAuthStatus,
    screenshotSession,
    handleRefreshLoginPreview,
  ]);

  const handleScreenshotClick = async (e: React.MouseEvent<HTMLImageElement>) => {
    if (!activeTask?.sessionId || !isBackendConnected || loginInteracting) return;
    const img = e.currentTarget;
    const rect = img.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const scaleX = (img.naturalWidth || rect.width) / rect.width;
    const scaleY = (img.naturalHeight || rect.height) / rect.height;
    const x = Math.round((e.clientX - rect.left) * scaleX);
    const y = Math.round((e.clientY - rect.top) * scaleY);
    setLoginInteracting(true);
    try {
      const shot = await interactSession(activeTask.sessionId, { action: 'click', x, y });
      if (shot) setLoginScreenshot(shot);
    } finally {
      setLoginInteracting(false);
    }
  };

  const handleSendLoginInput = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeTask?.sessionId || !loginInputText || loginInteracting) return;
    const valueToSend = loginInputText;
    setLoginInputText('');
    setLoginInteracting(true);
    try {
      const shot = await interactSession(activeTask.sessionId, {
        action: 'type',
        text: valueToSend,
      });
      if (shot) setLoginScreenshot(shot);
    } finally {
      setLoginInteracting(false);
    }
  };

  const handleSendLoginKey = async (key: string) => {
    if (!activeTask?.sessionId || loginInteracting) return;
    setLoginInteracting(true);
    try {
      const shot = await interactSession(activeTask.sessionId, { action: 'key', key });
      if (shot) setLoginScreenshot(shot);
    } finally {
      setLoginInteracting(false);
    }
  };
  const orderedSteps = activeTask?.plan?.ordered_steps ?? [];
  const hasStoredPlan = Boolean(activeTask && !activeTask.isPreview && orderedSteps.length > 0);
  const canReplaySteps =
    hasStoredPlan &&
    activeTask !== null &&
    activeTask.status !== 'running' &&
    activeTask.status !== 'planning' &&
    activeTask.status !== 'queued';
  const blockMidPlanStateful = activeTask ? isStatefulMidPlanUnsupported(activeTask) : false;

  const handleReplayStep = async (taskId: string, stepNumber: number) => {
    setReplayingStep(stepNumber);
    setStepReplayError(null);
    try {
      const res = await replayTaskStep(taskId, stepNumber);
      if (!res) {
        setStepReplayError(`Unable to replay from Step ${stepNumber}.`);
      }
    } finally {
      setReplayingStep(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="font-display text-2xl font-bold text-white">
            Execution & Verification
          </h1>
          <p className="mt-1 text-sm text-zinc-400">
            AI-generated plan, step-by-step Playwright execution trace, extracted data, and verification results.
          </p>
        </div>

        {tasks.length > 0 && (
          <select
            aria-label="Select task run"
            value={activeTask?.id ?? ''}
            onChange={(e) => setActiveTaskId(e.target.value)}
            className="rounded-xl border border-white/10 bg-[#0b0f0d] px-3 py-2 font-mono text-xs text-white outline-none focus:border-emerald-500/50"
          >
            {tasks.map((t) => (
              <option key={t.id} value={t.id}>
                {t.id} · {t.status.toUpperCase()}
              </option>
            ))}
          </select>
        )}
      </div>

      {!activeTask ? (
        <GlassCard>
          <EmptyState
            icon={ShieldCheck}
            title="No execution trace selected"
            description="Run a task from the Dashboard to inspect its AI plan, DOM steps, and verification assertions here."
            action={
              <button
                type="button"
                onClick={() => setActiveSection('dashboard')}
                className="rounded-xl border border-emerald-500/30 bg-emerald-500/12 px-4 py-2 text-xs font-medium text-emerald-300 hover:bg-emerald-500/20"
              >
                Dispatch a Task
              </button>
            }
          />
        </GlassCard>
      ) : (
        <div className="space-y-6">
          {/* Login Required Banner if paused for user authentication */}
          {activeTask.status === 'login_required' && (
            <GlassCard elevated className="p-4 border-amber-400/40 space-y-4">
              <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <div className="flex items-start gap-3">
                  <Lock className="mt-0.5 h-5 w-5 shrink-0 text-amber-300" />
                  <div>
                    <div className="text-sm font-semibold text-white">
                      Login Required (Step {activeTask.pendingApprovalStep ?? '—'})
                    </div>
                    <p className="mt-0.5 text-xs text-zinc-300">
                      {loginFeedback ??
                        activeTask.errorMessage ??
                        'Website authentication is required. Complete login, OTP, or CAPTCHA directly in the browser session below. Z-Operator never stores your password and will automatically resume once authenticated.'}
                    </p>
                  </div>
                </div>
                <div className="flex shrink-0 flex-wrap items-center gap-2">
                  <button
                    type="button"
                    disabled={loginPreviewLoading || !activeTask.sessionId}
                    onClick={() => void handleRefreshLoginPreview()}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.04] px-3 py-2 text-xs font-medium text-zinc-200 hover:bg-white/[0.08] disabled:opacity-40"
                  >
                    <RefreshCw className={`h-3.5 w-3.5 ${loginPreviewLoading ? 'animate-spin' : ''}`} />
                    Refresh Preview
                  </button>
                  <button
                    type="button"
                    disabled={loginChecking || isBusy}
                    onClick={() => void handleCheckAuthNow()}
                    className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-3.5 py-2 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                  >
                    {loginChecking ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <KeyRound className="h-3.5 w-3.5" />
                    )}
                    Check Login & Resume
                  </button>
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() => void cancelTask(activeTask.id)}
                    className="inline-flex items-center gap-1.5 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs font-medium text-rose-300 hover:bg-rose-500/20 disabled:opacity-40"
                  >
                    <Square className="h-3.5 w-3.5" />
                    Cancel
                  </button>
                </div>
              </div>

              {activeTask.browserEngine === 'chrome_extension' && (
                <div className="rounded-xl border border-amber-400/25 bg-amber-400/[0.05] px-3.5 py-2.5 text-xs text-amber-100">
                  Log in directly inside your active Chrome tab. Z-Operator checks authentication status every 3 seconds and will resume this task automatically once signed in.
                </div>
              )}

              {activeTask.sessionId && (
                <div className="rounded-xl border border-white/10 bg-black/40 p-3 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-zinc-400">
                    <span>
                      Session: <span className="font-mono text-zinc-200">{activeTask.sessionId}</span>
                      {loginScreenshot?.currentUrl ? ` · ${loginScreenshot.currentUrl}` : ''}
                    </span>
                    <span className="text-emerald-300/90">
                      Click any field in the preview, then type below (auto-checks every 3s)
                    </span>
                  </div>

                  {loginScreenshot ? (
                    <div className="overflow-hidden rounded-lg border border-white/10 bg-zinc-950">
                      <img
                        src={`data:${loginScreenshot.mimeType};base64,${loginScreenshot.imageBase64}`}
                        alt="Interactive browser login session"
                        onClick={(e) => void handleScreenshotClick(e)}
                        className="w-full max-h-[420px] object-contain cursor-crosshair select-none"
                      />
                    </div>
                  ) : (
                    <div className="flex h-40 items-center justify-center rounded-lg border border-dashed border-white/10 text-xs text-zinc-500">
                      {loginPreviewLoading
                        ? 'Loading live browser session...'
                        : 'Click "Refresh Preview" to view the live login page.'}
                    </div>
                  )}

                  <form onSubmit={(e) => void handleSendLoginInput(e)} className="flex flex-wrap items-center gap-2">
                    <input
                      type={maskLoginInput ? 'password' : 'text'}
                      value={loginInputText}
                      onChange={(e) => setLoginInputText(e.target.value)}
                      placeholder="Type email, username, password, or OTP into focused field..."
                      autoComplete="off"
                      className="min-w-[220px] flex-1 rounded-xl border border-white/10 bg-[#0b0f0d] px-3 py-2 text-xs text-white placeholder:text-zinc-500 outline-none focus:border-emerald-500/50"
                    />
                    <button
                      type="button"
                      onClick={() => setMaskLoginInput((v) => !v)}
                      className="rounded-xl border border-white/10 bg-white/[0.04] px-2.5 py-2 text-[11px] text-zinc-300 hover:bg-white/[0.08]"
                    >
                      {maskLoginInput ? 'Show' : 'Hide'}
                    </button>
                    <button
                      type="submit"
                      disabled={!loginInputText || loginInteracting}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-amber-400 px-3 py-2 text-xs font-semibold text-zinc-950 hover:bg-amber-300 disabled:opacity-40"
                    >
                      <Send className="h-3.5 w-3.5" />
                      Send Text
                    </button>
                    <button
                      type="button"
                      disabled={loginInteracting}
                      onClick={() => void handleSendLoginKey('Enter')}
                      className="rounded-xl border border-white/10 bg-white/[0.04] px-3 py-2 text-xs font-medium text-zinc-200 hover:bg-white/[0.08] disabled:opacity-40"
                    >
                      Press Enter
                    </button>
                  </form>
                </div>
              )}
            </GlassCard>
          )}

          {/* Approval Gate Banner if paused */}
          {activeTask.status === 'awaiting_approval' && (
            <GlassCard elevated className="p-4 border-amber-400/35">
              <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                <div className="flex items-start gap-3">
                  <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-amber-300" />
                  <div>
                    <div className="text-sm font-semibold text-white">
                      Human Approval Required (Step {activeTask.pendingApprovalStep ?? '—'})
                    </div>
                    <p className="mt-0.5 text-xs text-zinc-300">
                      {activeTask.errorMessage ??
                        'Execution paused at a sensitive browser action. Approve to continue or reject to cancel.'}
                    </p>
                  </div>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() =>
                      void approveTask(
                        activeTask.id,
                        true,
                        activeTask.pendingApprovalStep ?? undefined
                      )
                    }
                    className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-3.5 py-2 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                  >
                    <CheckCircle2 className="h-3.5 w-3.5" />
                    Approve & Resume
                  </button>
                  <button
                    type="button"
                    disabled={isBusy}
                    onClick={() =>
                      void approveTask(
                        activeTask.id,
                        false,
                        activeTask.pendingApprovalStep ?? undefined
                      )
                    }
                    className="inline-flex items-center gap-1.5 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3.5 py-2 text-xs font-medium text-rose-300 hover:bg-rose-500/20 disabled:opacity-40"
                  >
                    <XCircle className="h-3.5 w-3.5" />
                    Reject
                  </button>
                </div>
              </div>
            </GlassCard>
          )}

          <div className="grid gap-6 lg:grid-cols-12">
            {/* Action Trace */}
            <GlassCard className="lg:col-span-7 p-5 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.06] pb-3.5">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="font-display text-sm font-semibold text-white">
                      Execution Step Timeline
                    </h2>
                    {activeTask.status === 'paused' ? (
                      <button
                        type="button"
                        onClick={() => {
                          setActiveTaskId(activeTask.id);
                          setActiveSection('task-centre');
                        }}
                        title="Open missing answers panel in Task Centre"
                        className="cursor-pointer rounded-full transition hover:brightness-110 focus:outline-none focus:ring-2 focus:ring-amber-400/60"
                      >
                        <StatusBadge label="USER INPUT REQUIRED" tone="amber" />
                      </button>
                    ) : (
                      <StatusBadge
                        label={activeTask.status.replace('_', ' ').toUpperCase()}
                        tone={
                          activeTask.status === 'completed'
                            ? 'emerald'
                            : activeTask.status === 'failed'
                            ? 'rose'
                            : activeTask.status === 'awaiting_approval' ||
                              activeTask.status === 'login_required' ||
                              activeTask.status === 'partial_success'
                            ? 'amber'
                            : 'mint'
                        }
                        pulse={activeTask.status === 'running' || activeTask.status === 'planning'}
                      />
                    )}
                    {activeTask.plan?.provider && (
                      <span className="rounded-md border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 font-mono text-[10px] text-emerald-300">
                        {activeTask.plan.provider}
                        {activeTask.plan.model ? ` · ${activeTask.plan.model}` : ''}
                      </span>
                    )}
                    {activeTask.parentTaskId && (
                      <button
                        type="button"
                        onClick={() => setActiveTaskId(activeTask.parentTaskId ?? null)}
                        className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 font-mono text-[10px] text-emerald-200 hover:bg-emerald-500/20"
                      >
                        Replayed from {activeTask.parentTaskId}
                      </button>
                    )}
                    {activeTask.isPreview && <StatusBadge label="UI Preview" tone="amber" />}
                  </div>
                  <p className="mt-1 text-xs text-zinc-400">
                    {activeTask.plan?.task_objective ?? activeTask.prompt}
                  </p>
                </div>

                <div className="flex items-center gap-2">
                  {activeTask.status === 'queued' && !activeTask.isPreview && (
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => void runTask(activeTask.id)}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-3 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                    >
                      <Play className="h-3 w-3 fill-current" />
                      Run
                    </button>
                  )}
                  {(activeTask.status === 'running' ||
                    activeTask.status === 'planning' ||
                    activeTask.status === 'queued') && (
                    <button
                      type="button"
                      disabled={isBusy}
                      onClick={() => void cancelTask(activeTask.id)}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-300 hover:bg-rose-500/20 disabled:opacity-40"
                    >
                      <Square className="h-3 w-3 fill-current" />
                      Cancel
                    </button>
                  )}
                </div>
              </div>

              {stepReplayError && (
                <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                  {stepReplayError}
                </div>
              )}

              {activeTask.steps.length === 0 ? (
                <EmptyState
                  compact
                  icon={Clock}
                  title="No steps planned yet"
                  description="Run or plan this task to generate and execute browser steps."
                />
              ) : (
                <div className="space-y-2.5">
                  {activeTask.steps.map((step) => {
                    const isInherited = Boolean(
                      step.note?.includes('[Inherited from parent task]')
                    );
                    const stepEligible =
                      canReplaySteps &&
                      step.index >= 1 &&
                      step.index <= orderedSteps.length &&
                      !(step.index > 1 && blockMidPlanStateful);
                    const isReplayingThis = isBusy && replayingStep === step.index;

                    return (
                      <div
                        key={step.id}
                        className={`rounded-xl border p-3.5 ${
                          step.status === 'awaiting_approval' || step.status === 'login_required'
                            ? 'border-amber-400/35 bg-amber-400/[0.06]'
                            : step.status === 'failed'
                            ? 'border-rose-500/30 bg-rose-500/[0.05]'
                            : 'border-white/[0.06] bg-white/[0.02]'
                        }`}
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2.5">
                            {step.status === 'completed' ? (
                              <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                            ) : step.status === 'running' ? (
                              <Loader2 className="h-4 w-4 animate-spin text-emerald-300" />
                            ) : step.status === 'failed' ? (
                              <XCircle className="h-4 w-4 text-rose-400" />
                            ) : step.status === 'awaiting_approval' || step.status === 'login_required' ? (
                              <AlertTriangle className="h-4 w-4 text-amber-300" />
                            ) : (
                              <Clock className="h-4 w-4 text-zinc-500" />
                            )}
                            <span className="text-xs font-semibold text-zinc-100">
                              Step {step.index}: {step.action}
                            </span>
                            {isInherited && (
                              <span className="rounded-md border border-emerald-500/25 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300">
                                Inherited
                              </span>
                            )}
                          </div>
                          <div className="flex items-center gap-2">
                            <span className="font-mono text-[11px] text-zinc-500">
                              {step.durationMs ? `${step.durationMs}ms` : step.status}
                            </span>
                            {stepEligible && (
                              <button
                                type="button"
                                disabled={isBusy || !isBackendConnected}
                                onClick={() => void handleReplayStep(activeTask.id, step.index)}
                                title={`Replay from Step ${step.index}`}
                                aria-label={`Replay Step ${step.index}`}
                                className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/30 bg-emerald-500/12 px-2 py-1 text-[11px] font-medium text-emerald-200 transition-colors hover:bg-emerald-500/22 disabled:cursor-not-allowed disabled:opacity-40"
                              >
                                {isReplayingThis ? (
                                  <Loader2 className="h-3 w-3 animate-spin" />
                                ) : (
                                  <RotateCcw className="h-3 w-3" />
                                )}
                                Replay Step
                              </button>
                            )}
                          </div>
                        </div>

                        {(step.target || step.selector) && (
                          <div className="mt-2 rounded-lg bg-black/40 px-2.5 py-1.5 font-mono text-[11px] text-emerald-200/90">
                            {step.target ?? step.selector}
                          </div>
                        )}
                        {step.note && (
                          <p className="mt-1.5 text-[11px] text-zinc-400">{step.note}</p>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </GlassCard>

            {/* Right Column: Verification Suite & Extracted Data */}
            <div className="lg:col-span-5 space-y-6">
              <GlassCard className="p-5 space-y-4">
                <div className="flex items-center justify-between border-b border-white/[0.06] pb-3.5">
                  <h2 className="font-display text-sm font-semibold text-white">
                    Verification Assertions
                  </h2>
                  <StatusBadge
                    label={`${
                      activeTask.verifications.filter((v) => v.status === 'passed').length
                    }/${activeTask.verifications.length} Passed`}
                    tone={
                      activeTask.verifications.some((v) => v.status === 'failed')
                        ? 'rose'
                        : 'emerald'
                    }
                  />
                </div>

                {activeTask.verifications.length === 0 ? (
                  <EmptyState
                    compact
                    icon={ShieldCheck}
                    title="No verification criteria yet"
                    description="Verification results appear once the task has been planned and executed."
                  />
                ) : (
                  <div className="space-y-3">
                    {activeTask.verifications.map((ver) => (
                      <div
                        key={ver.id}
                        className="rounded-xl border border-white/[0.06] bg-black/30 p-3.5 space-y-2"
                      >
                        <div className="flex items-start justify-between gap-3">
                          <p className="min-w-0 flex-1 break-words text-xs font-semibold text-white">
                            {formatAssertionLabel(ver.label)}
                          </p>
                          <div className="shrink-0">
                            <StatusBadge
                              label={ver.status.toUpperCase()}
                              tone={
                                ver.status === 'passed'
                                  ? 'emerald'
                                  : ver.status === 'failed'
                                  ? 'rose'
                                  : 'neutral'
                              }
                            />
                          </div>
                        </div>
                        <p className="text-[11px] leading-relaxed text-zinc-400">
                          {ver.detail}
                        </p>
                      </div>
                    ))}
                  </div>
                )}
              </GlassCard>

              <GlassCard className="p-5 space-y-4">
                <div className="flex items-center justify-between border-b border-white/[0.06] pb-3.5">
                  <div className="flex items-center gap-2">
                    <Database className="h-4 w-4 text-emerald-400" />
                    <h2 className="font-display text-sm font-semibold text-white">
                      Extracted Data
                    </h2>
                  </div>
                  <span className="font-mono text-[11px] text-zinc-400">
                    {activeTask.structuredResults?.totalExtracted ??
                      (activeTask.extractedData ?? []).length}{' '}
                    record(s)
                  </span>
                </div>

                <StructuredResultsPanel
                  structuredResults={activeTask.structuredResults}
                  fallbackExtractedData={activeTask.extractedData}
                  onCopySuccess={(label) =>
                    pushToast({ title: label, tone: 'emerald' })
                  }
                />

                {(() => {
                  const genFile = (
                    activeTask.structuredResults as unknown as
                      | Record<string, unknown>
                      | undefined
                  )?.generated_file as
                    | { id?: string; originalFilename?: string; storageStatus?: string }
                    | undefined;
                  if (!genFile?.originalFilename) return null;
                  return (
                    <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3.5 py-2.5 text-xs">
                      <div className="text-emerald-200">
                        <span className="font-semibold">Saved Workbook:</span>{' '}
                        {genFile.originalFilename}
                      </div>
                      <div className="flex items-center gap-2">
                        {genFile.id && (
                          <button
                            type="button"
                            onClick={() =>
                              void downloadGeneratedFile(
                                genFile.id as string,
                                genFile.originalFilename as string
                              )
                            }
                            className="rounded-lg border border-emerald-400/40 bg-emerald-500/20 px-2.5 py-1 font-semibold text-emerald-100 hover:bg-emerald-500/30"
                          >
                            Download
                          </button>
                        )}
                        <button
                          type="button"
                          onClick={() => setActiveSection('generated-files')}
                          className="rounded-lg border border-white/15 bg-white/5 px-2.5 py-1 font-medium text-zinc-200 hover:bg-white/10"
                        >
                          Open Generated Files
                        </button>
                      </div>
                    </div>
                  );
                })()}
              </GlassCard>
            </div>
          </div>

          {/* Chronological Execution Logs */}
          <GlassCard className="p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.06] pb-3.5">
              <div className="flex items-center gap-2">
                <Terminal className="h-4 w-4 text-emerald-400" />
                <h2 className="font-display text-sm font-semibold text-white">
                  Execution Logs
                </h2>
                {logsData && (
                  <span className="rounded-md border border-white/10 bg-white/[0.03] px-2 py-0.5 font-mono text-[10px] text-zinc-300">
                    {logsData.total} entries
                  </span>
                )}
              </div>

              {!activeTask.isPreview && isBackendConnected && (
                <button
                  type="button"
                  disabled={logsLoading}
                  onClick={() => void loadTaskLogs(activeTask.id, logsOffset)}
                  aria-label="Refresh Logs"
                  className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.03] px-3 py-1.5 text-xs font-medium text-zinc-300 hover:bg-white/[0.08] hover:text-white disabled:opacity-40"
                >
                  <RefreshCw className={`h-3.5 w-3.5 ${logsLoading ? 'animate-spin' : ''}`} />
                  Refresh
                </button>
              )}
            </div>

            {activeTask.isPreview || !isBackendConnected ? (
              <EmptyState
                compact
                icon={Terminal}
                title="Execution logs unavailable"
                description="Connect to the FastAPI backend to inspect persisted chronological execution logs."
              />
            ) : logsLoading && !logsData ? (
              <div className="flex items-center justify-center gap-2 py-8 text-xs text-zinc-400">
                <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
                Loading execution logs…
              </div>
            ) : logsError ? (
              <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-xs text-rose-200 space-y-2.5">
                <div className="flex items-center gap-2 font-medium">
                  <AlertCircle className="h-4 w-4 text-rose-400" />
                  {logsError}
                </div>
                <button
                  type="button"
                  onClick={() => void loadTaskLogs(activeTask.id, logsOffset)}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-rose-400/30 bg-rose-500/15 px-3 py-1.5 text-xs font-medium text-rose-100 hover:bg-rose-500/25"
                >
                  <RefreshCw className="h-3 w-3" />
                  Retry
                </button>
              </div>
            ) : !logsData || logsData.logs.length === 0 ? (
              <EmptyState
                compact
                icon={Terminal}
                title="No execution logs recorded yet"
                description="Chronological audit logs emitted by the API, orchestrator, and browser engine will appear here."
              />
            ) : (
              <>
                <div className="space-y-2">
                  {logsData.logs.map((log) => {
                    const levelTone =
                      log.level.toUpperCase() === 'ERROR'
                        ? 'rose'
                        : log.level.toUpperCase() === 'WARNING' ||
                          log.level.toUpperCase() === 'WARN'
                        ? 'amber'
                        : 'emerald';
                    return (
                      <div
                        key={log.id}
                        className="rounded-xl border border-white/[0.06] bg-black/30 px-3.5 py-2.5 text-xs space-y-1.5"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <StatusBadge label={log.level.toUpperCase()} tone={levelTone} />
                            <span className="rounded-md border border-white/10 bg-white/[0.03] px-2 py-0.5 font-mono text-[10px] text-zinc-300">
                              {log.source}
                            </span>
                            {log.stepNumber !== null && log.stepNumber !== undefined && (
                              <span className="rounded-md border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 font-mono text-[10px] text-emerald-300">
                                Step {log.stepNumber}
                              </span>
                            )}
                          </div>
                          <span className="font-mono text-[10px] text-zinc-500">
                            {new Date(log.createdAt).toLocaleString()}
                          </span>
                        </div>

                        <p className="text-zinc-200">{log.message}</p>

                        {log.metadata && Object.keys(log.metadata).length > 0 && (
                          <pre className="overflow-x-auto rounded-lg bg-black/40 px-2.5 py-1.5 font-mono text-[10px] text-zinc-400">
                            {JSON.stringify(log.metadata)}
                          </pre>
                        )}
                      </div>
                    );
                  })}
                </div>

                {logsData.total > 0 && (
                  <div className="flex items-center justify-between border-t border-white/[0.06] pt-3 text-xs text-zinc-400">
                    <span>
                      Showing {logsData.offset + 1}–{logsData.offset + logsData.logs.length} of{' '}
                      {logsData.total}
                    </span>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={logsLoading || logsData.offset === 0}
                        onClick={() => {
                          const next = Math.max(0, logsData.offset - LOGS_PAGE_SIZE);
                          setLogsOffset(next);
                          void loadTaskLogs(activeTask.id, next);
                        }}
                        className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-1 text-xs text-zinc-300 hover:bg-white/[0.08] disabled:opacity-40"
                      >
                        <ChevronLeft className="h-3.5 w-3.5" />
                        Previous Logs
                      </button>
                      <button
                        type="button"
                        disabled={logsLoading || !logsData.hasMore}
                        onClick={() => {
                          const next = logsData.offset + LOGS_PAGE_SIZE;
                          setLogsOffset(next);
                          void loadTaskLogs(activeTask.id, next);
                        }}
                        className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-1 text-xs text-zinc-300 hover:bg-white/[0.08] disabled:opacity-40"
                      >
                        Next Logs
                        <ChevronRight className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>
                )}
              </>
            )}
          </GlassCard>
        </div>
      )}
    </div>
  );
};
