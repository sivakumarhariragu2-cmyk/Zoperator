import React from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Database,
  Loader2,
  Play,
  ShieldCheck,
  Square,
  XCircle,
} from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import { StructuredResultsPanel } from '../results/StructuredResultsPanel';
import { EmptyState } from '../ui/EmptyState';
import { GlassCard } from '../ui/GlassCard';
import { StatusBadge } from '../ui/StatusBadge';

export const ExecutionVerificationView: React.FC = () => {
  const {
    tasks,
    busyTaskIds,
    activeTask,
    setActiveTaskId,
    setActiveSection,
    runTask,
    approveTask,
    cancelTask,
    pushToast,
  } = useOperator();

  const isBusy = activeTask ? Boolean(busyTaskIds[activeTask.id]) : false;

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
                            : activeTask.status === 'awaiting_approval'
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

              {activeTask.steps.length === 0 ? (
                <EmptyState
                  compact
                  icon={Clock}
                  title="No steps planned yet"
                  description="Run or plan this task to generate and execute browser steps."
                />
              ) : (
                <div className="space-y-2.5">
                  {activeTask.steps.map((step) => (
                    <div
                      key={step.id}
                      className={`rounded-xl border p-3.5 ${
                        step.status === 'awaiting_approval'
                          ? 'border-amber-400/35 bg-amber-400/[0.06]'
                          : step.status === 'failed'
                          ? 'border-rose-500/30 bg-rose-500/[0.05]'
                          : 'border-white/[0.06] bg-white/[0.02]'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2.5">
                          {step.status === 'completed' ? (
                            <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                          ) : step.status === 'running' ? (
                            <Loader2 className="h-4 w-4 animate-spin text-emerald-300" />
                          ) : step.status === 'failed' ? (
                            <XCircle className="h-4 w-4 text-rose-400" />
                          ) : step.status === 'awaiting_approval' ? (
                            <AlertTriangle className="h-4 w-4 text-amber-300" />
                          ) : (
                            <Clock className="h-4 w-4 text-zinc-500" />
                          )}
                          <span className="text-xs font-semibold text-zinc-100">
                            Step {step.index}: {step.action}
                          </span>
                        </div>
                        <span className="font-mono text-[11px] text-zinc-500">
                          {step.durationMs ? `${step.durationMs}ms` : step.status}
                        </span>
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
                  ))}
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
                        className="rounded-xl border border-white/[0.06] bg-black/30 p-3.5"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-xs font-semibold text-white">{ver.label}</span>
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
                        <p className="mt-1.5 text-[11px] leading-relaxed text-zinc-400">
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
              </GlassCard>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
