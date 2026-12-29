import React, { useRef, useState } from 'react';
import { motion } from 'framer-motion';
import {
  Activity,
  ArrowRight,
  BarChart3,
  CheckCircle2,
  Clock,
  Cpu,
  Globe,
  Loader2,
  Play,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  Square,
  Terminal,
} from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import type { BrowserEngineChoice, ExecutionMode } from '../../types/zoperator';
import { ZEmblem3D } from '../brand/ZEmblem3D';
import { EmeraldWaveform } from '../ui/EmeraldWaveform';
import { EmptyState } from '../ui/EmptyState';
import { GlassCard } from '../ui/GlassCard';
import { StatusBadge } from '../ui/StatusBadge';
import { ZVoicePanel } from '../voice/ZVoicePanel';

export const DashboardView: React.FC = () => {
  const {
    commandDraft,
    setCommandDraft,
    executionMode,
    setExecutionMode,
    browserEngine,
    setBrowserEngine,
    extensionStatus,
    refreshExtensionStatus,
    startExtensionPairing,
    disconnectExtension,
    startTask,
    approveTask,
    cancelTask,
    tasks,
    workflows,
    busyTaskIds,
    activeTask,
    setActiveTaskId,
    sessions,
    systemHealth,
    refreshConnection,
    setActiveSection,
    settings,
  } = useOperator();

  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (!commandDraft.trim()) return;
    void startTask(commandDraft, executionMode);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLTextAreaElement>) => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
      e.preventDefault();
      if (commandDraft.trim()) {
        void startTask(commandDraft, executionMode);
      }
    }
  };

  const applySuggestion = (prompt: string) => {
    setCommandDraft(prompt);
    textareaRef.current?.focus();
  };

  // Compute statistics strictly from actual tasks in state (never fabricated)
  const totalTasks = tasks.length;
  const completedTasks = tasks.filter((t) => t.status === 'completed');
  const runningTasks = tasks.filter(
    (t) => t.status === 'running' || t.status === 'planning' || t.status === 'queued'
  );
  const hasRealTasks = tasks.some((t) => !t.isPreview);
  const avgDurationMs =
    completedTasks.length > 0
      ? Math.round(
          completedTasks.reduce((acc, t) => acc + (t.durationMs ?? 0), 0) /
            completedTasks.length
        )
      : null;

  const isBackendConnected = systemHealth.status === 'connected';
  const [pairingCode, setPairingCode] = useState<string | null>(null);
  const [pairingBusy, setPairingBusy] = useState(false);
  const savedWorkflows = workflows.filter((wf) => !wf.isPreview);
  const primarySession = sessions.find((s) => !s.isPreview) ?? (isBackendConnected ? null : sessions[0] ?? null);
  const hasRealSession = Boolean(primarySession && !primarySession.isPreview);
  const isRunningAny = runningTasks.length > 0;
  const activeTaskBusy = activeTask ? Boolean(busyTaskIds[activeTask.id]) : false;

  // User-friendly Browser Session Overview fields
  const browserConnectionLabel = isBackendConnected
    ? hasRealSession
      ? 'Connected'
      : 'Connected (Standby)'
    : activeTask?.isPreview
    ? 'Preview Mode (Offline)'
    : 'Disconnected';

  const browserAvailabilityLabel = isBackendConnected
    ? primarySession?.status === 'active'
      ? 'In Use'
      : 'Ready for Tasks'
    : 'Unavailable — Backend Offline';

  const currentWebpageLabel =
    hasRealSession && primarySession?.currentUrl
      ? primarySession.currentUrl
      : 'No active webpage';

  const currentTaskStatusLabel = activeTask
    ? activeTask.isPreview
      ? `${activeTask.status.charAt(0).toUpperCase() + activeTask.status.slice(1)} (Preview)`
      : activeTask.status.charAt(0).toUpperCase() + activeTask.status.slice(1)
    : 'Idle';

  return (
    <div className="space-y-6">
      {/* Command-First Hero Header */}
      <GlassCard elevated className="relative overflow-hidden p-5 sm:p-7">
        <div className="flex flex-col gap-6 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex flex-col gap-5 sm:flex-row sm:items-center">
            <ZEmblem3D active={isRunningAny} />

            <div className="max-w-2xl">
              <div className="inline-flex items-center gap-2 rounded-full border border-emerald-500/25 bg-emerald-500/10 px-3 py-1 text-[11px] font-medium text-emerald-300">
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" />
                Z-Operator Autonomous Control
              </div>
              <h1 className="mt-3 font-display text-2xl font-bold tracking-tight text-white sm:text-3xl">
                Command autonomous browser workflows in plain language.
              </h1>
              <p className="mt-2 text-sm leading-relaxed text-zinc-400">
                Dispatch multi-step navigation, structured extraction, and post-action verification
                with complete operator visibility.
              </p>
            </div>
          </div>

          {/* System Connection Status Card */}
          <div className="shrink-0 rounded-2xl border border-white/[0.08] bg-[#080b09] p-4 sm:min-w-[250px]">
            <div className="flex items-center justify-between gap-3">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-zinc-400">
                System Connection
              </span>
              <button
                type="button"
                onClick={() => void refreshConnection()}
                className="inline-flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] font-medium text-emerald-300 transition-colors hover:bg-emerald-500/15"
              >
                <RefreshCw
                  className={`h-3 w-3 ${
                    systemHealth.status === 'connecting' ? 'animate-spin' : ''
                  }`}
                />
                Sync
              </button>
            </div>
            <div className="mt-2.5 flex items-center gap-2">
              <StatusBadge
                label={
                  isBackendConnected
                    ? 'Engine Connected'
                    : systemHealth.status === 'connecting'
                    ? 'Checking Engine…'
                    : 'Backend Offline'
                }
                tone={
                  isBackendConnected
                    ? 'emerald'
                    : systemHealth.status === 'connecting'
                    ? 'mint'
                    : 'amber'
                }
                pulse={isBackendConnected}
              />
            </div>
            <p className="mt-2 font-mono text-[11px] text-zinc-500">
              {isBackendConnected
                ? `Response ${systemHealth.latencyMs ?? 0}ms`
                : 'Preview mode active until connected'}
            </p>
          </div>
        </div>

        {/* Natural-Language Command Bar */}
        <form onSubmit={handleSubmit} className="mt-7">
          <div className="rounded-2xl border border-emerald-500/25 bg-[#060807] p-3.5 transition-colors focus-within:border-emerald-400/55">
            <div className="flex items-start gap-3">
              <div className="mt-1 hidden sm:flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-emerald-500/20 bg-emerald-500/10 text-emerald-300">
                <Terminal className="h-4 w-4" />
              </div>
              <textarea
                ref={textareaRef}
                rows={2}
                value={commandDraft}
                onChange={(e) => setCommandDraft(e.target.value)}
                onKeyDown={handleKeyDown}
                aria-label="Natural-language task command"
                placeholder="Describe what you want Z-Operator to do… e.g., 'Open the pricing page, compare enterprise plans, and verify the annual billing toggle.'"
                className="w-full resize-none bg-transparent py-1 text-sm text-white placeholder:text-zinc-500 focus:outline-none"
              />
            </div>

            <div className="mt-3 flex flex-wrap items-center justify-between gap-3 border-t border-white/[0.06] pt-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-[11px] font-medium text-zinc-500">Mode:</span>
                {(
                  [
                    { id: 'autonomous', label: 'Autonomous' },
                    { id: 'supervised', label: 'Supervised' },
                    { id: 'verify-only', label: 'Verify-Only' },
                  ] as { id: ExecutionMode; label: string }[]
                ).map((m) => (
                  <button
                    key={m.id}
                    type="button"
                    onClick={() => setExecutionMode(m.id)}
                    className={`rounded-lg px-2.5 py-1 text-[11px] font-medium transition-colors ${
                      executionMode === m.id
                        ? 'bg-emerald-500/20 text-emerald-200 border border-emerald-500/35'
                        : 'text-zinc-400 border border-white/[0.06] hover:bg-white/[0.04] hover:text-zinc-200'
                    }`}
                  >
                    {m.label}
                  </button>
                ))}
                <span className="hidden md:inline-block ml-2 font-mono text-[11px] text-zinc-500">
                  Ctrl + Enter
                </span>
                {executionMode === 'autonomous' && (
                  <div className="flex items-center gap-1.5 ml-0 sm:ml-3 pl-0 sm:pl-3 sm:border-l sm:border-white/[0.08]">
                    <span className="text-[11px] font-medium text-zinc-500">Engine:</span>
                    {(
                      [
                        { id: 'playwright', label: 'Playwright (Default)' },
                        { id: 'browser_use', label: 'Browser Use (Autonomous)' },
                        { id: 'chrome_extension', label: 'Chrome Extension' },
                      ] as { id: BrowserEngineChoice; label: string }[]
                    ).map((eng) => (
                      <button
                        key={eng.id}
                        type="button"
                        onClick={() => setBrowserEngine(eng.id)}
                        className={`rounded-lg px-2.5 py-1 text-[11px] font-medium transition-colors ${
                          browserEngine === eng.id
                            ? 'bg-emerald-500/20 text-emerald-200 border border-emerald-500/35'
                            : 'text-zinc-400 border border-white/[0.06] hover:bg-white/[0.04] hover:text-zinc-200'
                        }`}
                      >
                        {eng.label}
                      </button>
                    ))}
                  </div>
                )}
              </div>

              <div className="flex items-center gap-3">
                {!isBackendConnected && settings.allowPreviewSimulation && (
                  <span className="text-[11px] text-amber-300/90">
                    Offline · UI Preview
                  </span>
                )}
                <button
                  type="submit"
                  disabled={!commandDraft.trim()}
                  className="inline-flex items-center gap-2 rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 transition-all hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  <Play className="h-3.5 w-3.5 fill-current" />
                  Start Task
                </button>
              </div>
            </div>
            {executionMode === 'autonomous' && browserEngine === 'chrome_extension' && (
              <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-white/[0.08] bg-white/[0.02] px-3 py-2 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                  <StatusBadge
                    label={extensionStatus.connected ? 'EXTENSION CONNECTED' : 'EXTENSION DISCONNECTED'}
                    tone={extensionStatus.connected ? 'emerald' : 'amber'}
                  />
                  {extensionStatus.connected && extensionStatus.activeTabUrl && (
                    <span className="max-w-[260px] truncate font-mono text-[11px] text-zinc-400">
                      Tab: {extensionStatus.activeTabUrl}
                    </span>
                  )}
                  {pairingCode && !extensionStatus.connected && (
                    <span className="rounded-md border border-emerald-500/35 bg-emerald-500/15 px-2 py-0.5 font-mono text-xs font-bold tracking-wider text-emerald-200">
                      Code: {pairingCode}
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <button
                    type="button"
                    onClick={() => void refreshExtensionStatus()}
                    className="rounded-lg border border-white/10 px-2.5 py-1 text-[11px] text-zinc-300 hover:bg-white/[0.05]"
                  >
                    Refresh
                  </button>
                  {extensionStatus.connected ? (
                    <button
                      type="button"
                      onClick={() => void disconnectExtension()}
                      className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-2.5 py-1 text-[11px] text-rose-300 hover:bg-rose-500/20"
                    >
                      Disconnect
                    </button>
                  ) : (
                    <button
                      type="button"
                      disabled={pairingBusy}
                      onClick={async () => {
                        setPairingBusy(true);
                        try {
                          const res = await startExtensionPairing();
                          if (res) setPairingCode(res.pairingCode);
                        } finally {
                          setPairingBusy(false);
                        }
                      }}
                      className="rounded-lg bg-emerald-500 px-2.5 py-1 text-[11px] font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                    >
                      {pairingBusy ? 'Generating…' : 'Generate Pairing Code'}
                    </button>
                  )}
                </div>
              </div>
            )}
          </div>
        </form>

        {/* Z-Voice AI Assistant */}
        <ZVoicePanel
          isBackendConnected={isBackendConnected}
          activeTask={activeTask}
          onStartTask={(finalInstruction) => startTask(finalInstruction, executionMode)}
        />

        {/* Suggested Tasks from Saved User Workflows */}
        <div className="mt-5">
          <div className="mb-2.5 flex items-center justify-between gap-2 text-[11px] font-medium text-zinc-400">
            <span className="inline-flex items-center gap-1.5">
              <Sparkles className="h-3.5 w-3.5 text-emerald-400" />
              Suggested tasks
            </span>
            {savedWorkflows.length > 0 && (
              <span className="font-mono text-[10px] text-zinc-500">
                {savedWorkflows.length} saved
              </span>
            )}
          </div>

          {savedWorkflows.length === 0 ? (
            <div className="flex flex-col items-start justify-between gap-3 rounded-xl border border-dashed border-white/[0.08] bg-white/[0.015] px-4 py-3.5 sm:flex-row sm:items-center">
              <p className="text-xs text-zinc-400">
                No saved workflows yet. Create a workflow to see your reusable tasks here.
              </p>
              <button
                type="button"
                onClick={() => setActiveSection('workflows')}
                className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/12 px-3 py-1.5 text-[11px] font-medium text-emerald-300 transition-colors hover:bg-emerald-500/20"
              >
                Go to Workflows
                <ArrowRight className="h-3 w-3" />
              </button>
            </div>
          ) : (
            <div className="grid gap-2.5 sm:grid-cols-2 xl:grid-cols-4">
              {savedWorkflows.map((wf) => (
                <button
                  key={wf.id}
                  type="button"
                  onClick={() => applySuggestion(wf.promptTemplate)}
                  className="group rounded-xl border border-white/[0.07] bg-white/[0.02] p-3 text-left transition-all hover:border-emerald-500/35 hover:bg-emerald-500/[0.06]"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate text-xs font-semibold text-zinc-100 group-hover:text-emerald-200">
                      {wf.name}
                    </span>
                    <span className="shrink-0 rounded-md bg-white/[0.04] px-1.5 py-0.5 font-mono text-[10px] text-zinc-400">
                      {wf.estimatedDuration}
                    </span>
                  </div>
                  <p className="mt-1.5 line-clamp-2 text-[11px] leading-relaxed text-zinc-400">
                    {wf.promptTemplate}
                  </p>
                </button>
              ))}
            </div>
          )}
        </div>
      </GlassCard>

      {/* Three Lower Dashboard Panels */}
      <div className="grid gap-6 lg:grid-cols-12">
        {/* Panel 1: Live Execution Activity + Subtle Emerald Waveform */}
        <GlassCard className="lg:col-span-5 flex flex-col p-5">
          <div className="flex items-center justify-between border-b border-white/[0.06] pb-3.5">
            <div className="flex items-center gap-2.5">
              <Activity className="h-4 w-4 text-emerald-400" />
              <h2 className="font-display text-sm font-semibold text-white">
                Live Execution Activity
              </h2>
            </div>

            <div className="flex items-center gap-3">
              <EmeraldWaveform active={isRunningAny} />
              {activeTask && (
                <button
                  type="button"
                  onClick={() => setActiveSection('execution-verification')}
                  className="inline-flex items-center gap-1 text-xs font-medium text-emerald-300 hover:text-emerald-200"
                >
                  Trace
                  <ArrowRight className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
          </div>

          {!activeTask ? (
            <EmptyState
              compact
              icon={Terminal}
              title="No active task execution"
              description="Enter a command above or choose a suggested task to watch live step progression."
            />
          ) : (
            <div className="mt-4 flex-1 space-y-3.5">
              <div className="flex flex-wrap items-start justify-between gap-3 rounded-xl border border-white/[0.06] bg-black/30 p-3.5">
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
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
                            : activeTask.status === 'running' || activeTask.status === 'planning'
                            ? 'mint'
                            : activeTask.status === 'awaiting_approval'
                            ? 'amber'
                            : activeTask.status === 'failed'
                            ? 'rose'
                            : 'neutral'
                        }
                        pulse={activeTask.status === 'running' || activeTask.status === 'planning'}
                      />
                    )}
                    {activeTask.plan?.provider && (
                      <span className="rounded-md border border-white/10 bg-white/[0.03] px-2 py-0.5 font-mono text-[10px] text-zinc-400">
                        {activeTask.plan.provider}
                      </span>
                    )}
                    {activeTask.isPreview && (
                      <StatusBadge label="UI Preview" tone="amber" />
                    )}
                  </div>
                  <p className="mt-2 line-clamp-2 text-xs font-medium text-zinc-100">
                    {activeTask.prompt}
                  </p>
                  {activeTask.status === 'paused' ? (
                    <div className="mt-2 rounded-lg border border-amber-500/25 bg-amber-500/[0.06] p-2.5 text-[11px] text-amber-200">
                      <p className="font-semibold text-amber-100">
                        User Input Required — Fill Missing Answers in Task Centre
                      </p>
                      <p className="mt-0.5 text-amber-200/85">
                        {activeTask.errorMessage ??
                          'Required form answers are missing. Open Task Centre to provide them and resume this task.'}
                      </p>
                    </div>
                  ) : (
                    activeTask.errorMessage && (
                      <p className="mt-1.5 text-[11px] text-amber-300/90">
                        {activeTask.errorMessage}
                      </p>
                    )
                  )}
                </div>

                <div className="flex shrink-0 flex-wrap items-center gap-2">
                  {activeTask.status === 'paused' && (
                    <button
                      type="button"
                      onClick={() => {
                        setActiveTaskId(activeTask.id);
                        setActiveSection('task-centre');
                      }}
                      className="inline-flex items-center gap-1.5 rounded-lg bg-amber-400 px-2.5 py-1.5 text-[11px] font-semibold text-zinc-950 hover:bg-amber-300"
                    >
                      Go to Task Centre
                      <ArrowRight className="h-3 w-3" />
                    </button>
                  )}
                  {activeTask.status === 'awaiting_approval' && (
                    <>
                      <button
                        type="button"
                        disabled={activeTaskBusy}
                        onClick={() =>
                          void approveTask(
                            activeTask.id,
                            true,
                            activeTask.pendingApprovalStep ?? undefined
                          )
                        }
                        className="inline-flex items-center gap-1.5 rounded-lg bg-emerald-500 px-2.5 py-1.5 text-[11px] font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                      >
                        Approve & Resume
                      </button>
                      <button
                        type="button"
                        disabled={activeTaskBusy}
                        onClick={() =>
                          void approveTask(
                            activeTask.id,
                            false,
                            activeTask.pendingApprovalStep ?? undefined
                          )
                        }
                        className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-[11px] font-medium text-rose-300 hover:bg-rose-500/20 disabled:opacity-40"
                      >
                        Reject
                      </button>
                    </>
                  )}
                  {(activeTask.status === 'running' ||
                    activeTask.status === 'planning' ||
                    activeTask.status === 'queued') && (
                    <button
                      type="button"
                      disabled={activeTaskBusy}
                      onClick={() => void cancelTask(activeTask.id)}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/30 bg-rose-500/10 px-2.5 py-1.5 text-[11px] font-medium text-rose-300 hover:bg-rose-500/20 disabled:opacity-40"
                    >
                      <Square className="h-3 w-3 fill-current" />
                      Stop
                    </button>
                  )}
                </div>
              </div>

              <div className="space-y-2">
                {activeTask.steps.map((step) => (
                  <motion.div
                    key={step.id}
                    initial={{ opacity: 0, y: 4 }}
                    animate={{ opacity: 1, y: 0 }}
                    className={`flex items-center justify-between gap-3 rounded-xl border px-3 py-2 text-xs ${
                      step.status === 'running'
                        ? 'border-emerald-500/35 bg-emerald-500/[0.07]'
                        : 'border-white/[0.05] bg-white/[0.015]'
                    }`}
                  >
                    <div className="flex items-center gap-2.5 min-w-0">
                      {step.status === 'completed' ? (
                        <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                      ) : step.status === 'running' ? (
                        <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-emerald-300" />
                      ) : (
                        <Clock className="h-3.5 w-3.5 shrink-0 text-zinc-500" />
                      )}
                      <span className="font-medium text-zinc-200 truncate">
                        {step.index}. {step.action}
                      </span>
                    </div>
                    {step.durationMs && (
                      <span className="shrink-0 font-mono text-[11px] text-zinc-400">
                        {step.durationMs}ms
                      </span>
                    )}
                  </motion.div>
                ))}
              </div>
            </div>
          )}
        </GlassCard>

        {/* Panel 2: Browser Session Overview (User-Friendly) */}
        <GlassCard className="lg:col-span-4 flex flex-col justify-between p-5">
          <div>
            <div className="flex items-center justify-between border-b border-white/[0.06] pb-3.5">
              <div className="flex items-center gap-2">
                <Globe className="h-4 w-4 text-emerald-400" />
                <h2 className="font-display text-sm font-semibold text-white">
                  Browser Session Overview
                </h2>
              </div>
              <button
                type="button"
                onClick={() => setActiveSection('browser-control')}
                className="inline-flex items-center gap-1 text-xs font-medium text-emerald-300 hover:text-emerald-200"
              >
                Manage
                <ArrowRight className="h-3.5 w-3.5" />
              </button>
            </div>

            <div className="mt-4 space-y-3">
              <div className="flex items-center justify-between rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-2.5">
                <span className="text-xs text-zinc-400">Connection</span>
                <StatusBadge
                  label={browserConnectionLabel}
                  tone={
                    isBackendConnected
                      ? 'emerald'
                      : activeTask?.isPreview
                      ? 'amber'
                      : 'neutral'
                  }
                  pulse={isBackendConnected}
                />
              </div>

              <div className="flex items-center justify-between rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-2.5">
                <span className="text-xs text-zinc-400">Availability</span>
                <span className="text-xs font-medium text-zinc-100">
                  {browserAvailabilityLabel}
                </span>
              </div>

              <div className="rounded-xl border border-white/[0.06] bg-black/30 px-3.5 py-2.5">
                <div className="text-[11px] text-zinc-400">Current Webpage</div>
                <div className="mt-1 truncate text-xs font-medium text-zinc-200">
                  {currentWebpageLabel}
                </div>
              </div>

              <div className="flex items-center justify-between rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-2.5">
                <span className="text-xs text-zinc-400">Task Status</span>
                <span className="text-xs font-medium text-emerald-200">
                  {currentTaskStatusLabel}
                </span>
              </div>
            </div>
          </div>

          <p className="mt-4 text-[11px] text-zinc-500">
            {isBackendConnected
              ? 'Live browser sessions are managed by the connected engine.'
              : 'Real browser sessions are unavailable while the backend is offline.'}
          </p>
        </GlassCard>

        {/* Panel 3: Task Statistics (Strictly Data-Backed) */}
        <GlassCard className="lg:col-span-3 flex flex-col justify-between p-5">
          <div>
            <div className="flex items-center justify-between border-b border-white/[0.06] pb-3.5">
              <div className="flex items-center gap-2">
                <BarChart3 className="h-4 w-4 text-emerald-400" />
                <h2 className="font-display text-sm font-semibold text-white">
                  Task Statistics
                </h2>
              </div>
              {totalTasks > 0 && !hasRealTasks && (
                <StatusBadge label="Preview" tone="amber" />
              )}
            </div>

            {totalTasks === 0 ? (
              <EmptyState
                compact
                icon={ShieldAlert}
                title="Awaiting execution data"
                description="Metrics appear once tasks are dispatched. No fabricated stats are shown."
              />
            ) : (
              <div className="mt-4 grid grid-cols-2 gap-2.5">
                <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-3">
                  <div className="text-[11px] text-zinc-400">Total Runs</div>
                  <div className="mt-1 font-display text-xl font-bold text-white">
                    {totalTasks}
                  </div>
                </div>
                <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-3">
                  <div className="text-[11px] text-zinc-400">Active</div>
                  <div className="mt-1 font-display text-xl font-bold text-emerald-300">
                    {runningTasks.length}
                  </div>
                </div>
                <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-3">
                  <div className="text-[11px] text-zinc-400">Completed</div>
                  <div className="mt-1 font-display text-xl font-bold text-white">
                    {completedTasks.length}
                  </div>
                </div>
                <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-3">
                  <div className="text-[11px] text-zinc-400">Avg Time</div>
                  <div className="mt-1 font-display text-xl font-bold text-white">
                    {avgDurationMs !== null ? `${(avgDurationMs / 1000).toFixed(1)}s` : '—'}
                  </div>
                </div>
              </div>
            )}
          </div>

          <div className="mt-4 flex items-center gap-2 text-[11px] text-zinc-500">
            <Cpu className="h-3.5 w-3.5 shrink-0 text-zinc-500" />
            <span>
              {hasRealTasks
                ? 'Computed from live engine records.'
                : 'Computed strictly from session runs.'}
            </span>
          </div>
        </GlassCard>
      </div>
    </div>
  );
};
