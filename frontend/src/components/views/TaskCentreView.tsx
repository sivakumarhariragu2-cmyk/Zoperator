import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowUpRight,
  CheckCircle2,
  CornerDownRight,
  GitBranch,
  ListChecks,
  Loader2,
  Play,
  RotateCcw,
  Search,
  Sparkles,
  Square,
  XCircle,
} from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import type { TaskRun, TaskStatus, WorkflowTemplate } from '../../types/zoperator';
import { EmptyState } from '../ui/EmptyState';
import { GlassCard } from '../ui/GlassCard';
import { StatusBadge } from '../ui/StatusBadge';
import { SaveAsWorkflowModal } from '../workflows/SaveAsWorkflowModal';
import { ContinueTaskModal } from '../modals/ContinueTaskModal';

type StatusFilter = 'all' | TaskStatus;

const STATUS_TABS: { id: StatusFilter; label: string }[] = [
  { id: 'all', label: 'All Runs' },
  { id: 'queued', label: 'Queued' },
  { id: 'running', label: 'Running' },
  { id: 'awaiting_approval', label: 'Approval' },
  { id: 'login_required', label: 'Login Required' },
  { id: 'completed', label: 'Completed' },
  { id: 'failed', label: 'Failed' },
  { id: 'cancelled', label: 'Cancelled' },
];

export const TaskCentreView: React.FC = () => {
  const {
    tasks,
    workflows,
    busyTaskIds,
    systemHealth,
    activeTaskId,
    setActiveTaskId,
    setActiveSection,
    connectGmail,
    gmailBusy,
    planTask,
    runTask,
    replayTask,
    continueTask,
    approveTask,
    submitTaskAnswers,
    cancelTask,
    startTask,
    setCommandDraft,
  } = useOperator();
  const [taskToSaveAsWorkflow, setTaskToSaveAsWorkflow] = useState<TaskRun | null>(null);
  const [taskToContinue, setTaskToContinue] = useState<TaskRun | null>(null);
  const [savedWorkflowBanner, setSavedWorkflowBanner] = useState<WorkflowTemplate | null>(null);
  const [answerDrafts, setAnswerDrafts] = useState<
    Record<string, Record<string, string | string[]>>
  >({});

  const updateAnswerDraft = (
    taskId: string,
    questionLabel: string,
    value: string | string[]
  ) => {
    setAnswerDrafts((prev) => ({
      ...prev,
      [taskId]: {
        ...(prev[taskId] ?? {}),
        [questionLabel]: value,
      },
    }));
  };

  const toggleCheckboxDraft = (
    taskId: string,
    questionLabel: string,
    option: string
  ) => {
    setAnswerDrafts((prev) => {
      const current = prev[taskId]?.[questionLabel];
      const list = Array.isArray(current) ? current : [];
      const next = list.includes(option)
        ? list.filter((item) => item !== option)
        : [...list, option];
      return {
        ...prev,
        [taskId]: {
          ...(prev[taskId] ?? {}),
          [questionLabel]: next,
        },
      };
    });
  };

  const [query, setQuery] = useState('');
  const [statusFilter, setStatusFilter] = useState<StatusFilter>('all');
  const answerPanelRefs = useRef<Record<string, HTMLDivElement | null>>({});

  useEffect(() => {
    if (!activeTaskId) return;
    const targetTask = tasks.find((t) => t.id === activeTaskId && t.status === 'paused');
    if (!targetTask) return;
    const panel = answerPanelRefs.current[activeTaskId];
    if (!panel) return;
    panel.scrollIntoView({ behavior: 'smooth', block: 'center' });
    const firstControl = panel.querySelector<HTMLElement>('input, button');
    firstControl?.focus();
  }, [activeTaskId, tasks]);

  const filteredTasks = useMemo(() => {
    return tasks.filter((t) => {
      const matchesStatus = statusFilter === 'all' || t.status === statusFilter;
      const matchesQuery =
        !query.trim() ||
        t.prompt.toLowerCase().includes(query.toLowerCase()) ||
        t.id.toLowerCase().includes(query.toLowerCase());
      return matchesStatus && matchesQuery;
    });
  }, [query, statusFilter, tasks]);

  const badgeToneFor = (status: TaskStatus) => {
    switch (status) {
      case 'completed':
        return 'emerald';
      case 'partial_success':
        return 'amber';
      case 'running':
      case 'planning':
        return 'mint';
      case 'failed':
        return 'rose';
      case 'awaiting_approval':
      case 'login_required':
      case 'paused':
        return 'amber';
      default:
        return 'neutral';
    }
  };

  const handleInspect = (task: TaskRun) => {
    setActiveTaskId(task.id);
    setActiveSection('execution-verification');
  };

  const handleCloneToCommand = (task: TaskRun) => {
    setCommandDraft(task.prompt);
    setActiveSection('dashboard');
  };

  const isBackendConnected = systemHealth.status === 'connected';

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="font-display text-2xl font-bold text-white">Task Centre</h1>
          <p className="mt-1 text-sm text-zinc-400">
            Monitor queued, planned, awaiting-approval, and completed autonomous browser tasks.
          </p>
        </div>

        <button
          type="button"
          onClick={() => setActiveSection('dashboard')}
          className="inline-flex items-center gap-2 self-start rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 transition-colors hover:bg-emerald-400"
        >
          <Play className="h-3.5 w-3.5 fill-current" />
          New Command
        </button>
      </div>

      {savedWorkflowBanner && (
        <GlassCard className="border-emerald-500/30 bg-emerald-500/[0.06] p-3.5">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-center gap-2 text-xs text-emerald-200">
              <CheckCircle2 className="h-4 w-4 text-emerald-400" />
              <span>
                Saved workflow <strong className="text-white">{savedWorkflowBanner.name}</strong> (
                <span className="font-mono">{savedWorkflowBanner.id}</span>)
              </span>
            </div>
            <button
              type="button"
              onClick={() => setActiveSection('workflows')}
              className="inline-flex items-center gap-1 rounded-xl border border-emerald-500/35 bg-emerald-500/15 px-3 py-1.5 text-xs font-semibold text-emerald-200 hover:bg-emerald-500/25"
            >
              View in Workflows
              <ArrowUpRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </GlassCard>
      )}

      {/* Filters & Search */}
      <GlassCard className="p-4">
        <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
          <div className="flex flex-wrap gap-1.5">
            {STATUS_TABS.map((tab) => (
              <button
                key={tab.id}
                type="button"
                onClick={() => setStatusFilter(tab.id)}
                className={`rounded-lg px-3 py-1.5 text-xs font-medium transition-colors ${
                  statusFilter === tab.id
                    ? 'bg-emerald-500/20 text-emerald-200 border border-emerald-500/35'
                    : 'text-zinc-400 border border-transparent hover:bg-white/[0.04] hover:text-zinc-200'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>

          <div className="relative w-full md:w-72">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-zinc-500" />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filter by prompt or ID…"
              className="w-full rounded-xl border border-white/10 bg-black/40 py-2 pl-9 pr-3 text-xs text-white placeholder:text-zinc-500 outline-none focus:border-emerald-500/50"
            />
          </div>
        </div>
      </GlassCard>

      {/* Task List */}
      <GlassCard className="overflow-hidden">
        {filteredTasks.length === 0 ? (
          <EmptyState
            icon={ListChecks}
            title={tasks.length === 0 ? 'No tasks dispatched yet' : 'No matching tasks'}
            description={
              tasks.length === 0
                ? 'Dispatch a natural-language task from the Dashboard to see it tracked here.'
                : 'Try clearing your search query or switching the status filter.'
            }
            action={
              tasks.length === 0 ? (
                <button
                  type="button"
                  onClick={() => setActiveSection('dashboard')}
                  className="rounded-xl border border-emerald-500/30 bg-emerald-500/12 px-4 py-2 text-xs font-medium text-emerald-300 hover:bg-emerald-500/20"
                >
                  Go to Dashboard
                </button>
              ) : undefined
            }
          />
        ) : (
          <div className="divide-y divide-white/[0.06]">
            {filteredTasks.map((task) => {
              const isBusy = Boolean(busyTaskIds[task.id]);
              const isActive =
                task.status === 'running' ||
                task.status === 'planning' ||
                task.status === 'queued';

              const isHighlightedPaused = task.status === 'paused';
              return (
                <div
                  key={task.id}
                  className={`flex flex-col gap-4 p-4 transition-colors hover:bg-white/[0.02] sm:flex-row sm:items-center sm:justify-between ${
                    isHighlightedPaused ? 'bg-amber-500/[0.03] ring-1 ring-inset ring-amber-500/35' : ''
                  }`}
                >
                  <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-xs text-zinc-400">{task.id}</span>
                      <StatusBadge
                        label={
                          task.status === 'paused'
                            ? 'USER INPUT REQUIRED'
                            : task.status.replace('_', ' ').toUpperCase()
                        }
                        tone={badgeToneFor(task.status)}
                        pulse={task.status === 'running' || task.status === 'planning'}
                      />
                      <span className="rounded-md border border-white/10 bg-white/[0.03] px-2 py-0.5 text-[10px] font-medium uppercase text-zinc-400">
                        {task.mode}
                      </span>
                      {task.plan?.provider && (
                        <span className="rounded-md border border-emerald-500/20 bg-emerald-500/10 px-2 py-0.5 font-mono text-[10px] text-emerald-300">
                          {task.plan.provider}
                        </span>
                      )}
                      {task.parentTaskId && (() => {
                        const firstRec = Array.isArray(task.structuredResults?.records)
                          ? (task.structuredResults?.records[0] as Record<string, unknown> | undefined)
                          : undefined;
                        const isContinuation =
                          Boolean(firstRec?.routing_mode || firstRec?.source_task_id) ||
                          task.steps.some((s) =>
                            ['excel_export', 'csv_export', 'pdf_export', 'filter_results', 'summarize_results', 'compare_results'].includes(s.action)
                          );
                        return (
                          <button
                            type="button"
                            onClick={() => setActiveTaskId(task.parentTaskId ?? null)}
                            title={`Jump to source task ${task.parentTaskId}`}
                            className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 font-mono text-[10px] text-emerald-200 hover:bg-emerald-500/20"
                          >
                            {isContinuation ? `Continued from ${task.parentTaskId}` : `Replayed from ${task.parentTaskId}`}
                          </button>
                        );
                      })()}
                      {task.isPreview && <StatusBadge label="UI Preview" tone="amber" />}
                    </div>

                    <p className="text-sm font-medium text-zinc-100">{task.prompt}</p>

                    {task.errorMessage && (
                      <p className="text-xs text-amber-300/90">{task.errorMessage}</p>
                    )}

                    {Array.isArray(task.structuredResults?.records) &&
                      typeof task.structuredResults.records[0]?.file_path === 'string' &&
                      (() => {
                        const exportMeta = task.structuredResults.records[0] as Record<string, unknown>;
                        const filePath = String(exportMeta.file_path);
                        const fileUri = `file:///${filePath.replace(/\\/g, '/')}`;
                        const rowsWritten = Number(exportMeta.rows_written ?? task.structuredResults?.totalExtracted ?? 0);
                        const routingMode = String(exportMeta.routing_mode ?? 'export_excel');
                        const sourceTaskId = String(exportMeta.source_task_id ?? task.parentTaskId ?? '');
                        return (
                          <div className="rounded-lg border border-emerald-500/25 bg-emerald-500/[0.06] p-3 text-xs text-zinc-200">
                            <div className="flex flex-wrap items-center justify-between gap-2 mb-1.5">
                              <span className="font-semibold text-emerald-300">
                                Continuation Export Summary
                              </span>
                              <span className="rounded bg-emerald-500/20 px-2 py-0.5 font-mono text-[10px] text-emerald-200">
                                {task.status === 'completed' ? 'Verified & Saved' : task.status}
                              </span>
                            </div>
                            <div className="grid grid-cols-1 gap-1 sm:grid-cols-2 text-[11px] text-zinc-300">
                              <div>
                                <span className="text-zinc-500">Continuation Task:</span>{' '}
                                <span className="font-mono text-zinc-100">{task.id}</span>
                              </div>
                              {sourceTaskId && (
                                <div>
                                  <span className="text-zinc-500">Parent Task:</span>{' '}
                                  <span className="font-mono text-zinc-100">{sourceTaskId}</span>
                                </div>
                              )}
                              <div>
                                <span className="text-zinc-500">Routing Mode:</span>{' '}
                                <span className="font-mono text-emerald-300">{routingMode}</span>
                              </div>
                              <div>
                                <span className="text-zinc-500">Reused Records:</span>{' '}
                                <span className="font-mono text-zinc-100">{rowsWritten}</span>
                              </div>
                            </div>
                            <div className="mt-2 truncate text-[11px]">
                              <span className="text-zinc-500">Saved File:</span>{' '}
                              <a
                                href={fileUri}
                                target="_blank"
                                rel="noreferrer"
                                className="font-mono text-emerald-300 underline hover:text-emerald-200"
                                title={filePath}
                              >
                                {filePath}
                              </a>
                            </div>
                          </div>
                        );
                      })()}

                    {Array.isArray(task.structuredResults?.records) &&
                      task.structuredResults.records[0]?.type === 'gmail_draft' &&
                      (() => {
                        const draft = task.structuredResults.records[0] as Record<string, unknown>;
                        const isConnected = Boolean(draft.connected);
                        const draftState = answerDrafts[task.id] ?? {};
                        const toVal =
                          typeof draftState.to === 'string'
                            ? draftState.to
                            : typeof draft.to === 'string'
                            ? draft.to
                            : '';
                        const subjectVal =
                          typeof draftState.subject === 'string'
                            ? draftState.subject
                            : typeof draft.subject === 'string'
                            ? draft.subject
                            : '';
                        const bodyVal =
                          typeof draftState.body === 'string'
                            ? draftState.body
                            : typeof draft.body === 'string'
                            ? draft.body
                            : '';

                        if (task.status === 'paused' && !isConnected) {
                          return (
                            <div
                              ref={(el) => {
                                answerPanelRefs.current[task.id] = el;
                              }}
                              className="mt-3 rounded-xl border border-amber-500/25 bg-amber-500/[0.04] p-3.5 flex flex-wrap items-center justify-between gap-3"
                            >
                              <div className="space-y-0.5">
                                <div className="text-xs font-semibold text-amber-200">
                                  Gmail OAuth Connection Required
                                </div>
                                <div className="text-[11px] text-zinc-400">
                                  Authorize your Gmail account via Google OAuth 2.0 (no password stored).
                                </div>
                              </div>
                              <button
                                type="button"
                                disabled={gmailBusy}
                                onClick={() => void connectGmail()}
                                className="rounded-xl bg-emerald-500 px-3.5 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                              >
                                Connect Gmail
                              </button>
                            </div>
                          );
                        }

                        if (task.status === 'paused') {
                          return (
                            <div
                              ref={(el) => {
                                answerPanelRefs.current[task.id] = el;
                              }}
                              className="mt-3 rounded-xl border border-amber-500/25 bg-amber-500/[0.04] p-3.5 space-y-2.5"
                            >
                              <div className="text-xs font-semibold text-amber-200">
                                User Input Required — Enter recipient email
                              </div>
                              <div className="flex flex-wrap items-center gap-2">
                                <input
                                  type="email"
                                  name={`zop-recipient-${task.id}`}
                                  autoComplete="new-password"
                                  data-lpignore="true"
                                  disabled={isBusy}
                                  value={toVal}
                                  onChange={(e) => updateAnswerDraft(task.id, 'to', e.target.value)}
                                  placeholder="Enter recipient email"
                                  aria-label="Enter recipient email"
                                  className="min-w-[240px] flex-1 rounded-lg border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs text-zinc-100 placeholder:text-zinc-500 focus:border-emerald-500/50 focus:outline-none"
                                />
                                <button
                                  type="button"
                                  disabled={
                                    isBusy || !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(toVal.trim())
                                  }
                                  onClick={() => {
                                    void submitTaskAnswers(task.id, {
                                      to: toVal.trim(),
                                    }).then(() => {
                                      setAnswerDrafts((prev) => {
                                        const next = { ...prev };
                                        delete next[task.id];
                                        return next;
                                      });
                                    });
                                  }}
                                  className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-3.5 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                                >
                                  Continue to Preview
                                </button>
                              </div>
                            </div>
                          );
                        }

                        if (task.status === 'awaiting_approval') {
                          return (
                            <div className="mt-3 rounded-xl border border-emerald-500/25 bg-emerald-500/[0.04] p-3.5 space-y-3">
                              <div className="flex items-center justify-between gap-2">
                                <span className="text-xs font-semibold text-emerald-200">
                                  Editable Email Preview
                                </span>
                                {typeof draft.sender === 'string' && draft.sender && (
                                  <span className="font-mono text-[11px] text-zinc-400">
                                    From: {draft.sender}
                                  </span>
                                )}
                              </div>
                              <div className="space-y-2">
                                <input
                                  type="email"
                                  name={`zop-preview-to-${task.id}`}
                                  autoComplete="new-password"
                                  data-lpignore="true"
                                  disabled={isBusy}
                                  value={toVal}
                                  onChange={(e) => updateAnswerDraft(task.id, 'to', e.target.value)}
                                  aria-label="Recipient Email"
                                  placeholder="Recipient email"
                                  className="w-full rounded-lg border border-white/10 bg-black/30 px-2.5 py-1.5 text-xs text-zinc-100 focus:border-emerald-500/50 focus:outline-none"
                                />
                                <input
                                  type="text"
                                  disabled={isBusy}
                                  value={subjectVal}
                                  onChange={(e) => updateAnswerDraft(task.id, 'subject', e.target.value)}
                                  aria-label="Email Subject"
                                  placeholder="Email subject"
                                  className="w-full rounded-lg border border-white/10 bg-black/30 px-2.5 py-1.5 text-xs text-zinc-100 focus:border-emerald-500/50 focus:outline-none"
                                />
                                <textarea
                                  rows={4}
                                  disabled={isBusy}
                                  value={bodyVal}
                                  onChange={(e) => updateAnswerDraft(task.id, 'body', e.target.value)}
                                  aria-label="Email Message"
                                  placeholder="Email message"
                                  className="w-full rounded-lg border border-white/10 bg-black/30 px-2.5 py-1.5 text-xs text-zinc-100 focus:border-emerald-500/50 focus:outline-none"
                                />
                              </div>
                              <div className="flex items-center justify-end gap-2">
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() =>
                                    void approveTask(
                                      task.id,
                                      false,
                                      task.pendingApprovalStep ?? undefined
                                    )
                                  }
                                  className="inline-flex items-center gap-1.5 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-300 hover:bg-rose-500/20 disabled:opacity-40"
                                >
                                  <XCircle className="h-3.5 w-3.5" />
                                  Reject
                                </button>
                                <button
                                  type="button"
                                  disabled={
                                    isBusy ||
                                    !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(toVal.trim()) ||
                                    !subjectVal.trim() ||
                                    !bodyVal.trim()
                                  }
                                  onClick={() =>
                                    void submitTaskAnswers(task.id, {
                                      to: toVal.trim(),
                                      subject: subjectVal.trim(),
                                      body: bodyVal.trim(),
                                      approve_and_send: 'true',
                                    })
                                  }
                                  className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-3.5 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                                >
                                  <CheckCircle2 className="h-3.5 w-3.5" />
                                  Approve & Send
                                </button>
                              </div>
                            </div>
                          );
                        }

                        return null;
                      })()}

                    {Array.isArray(task.structuredResults?.records) &&
                      task.structuredResults.records[0]?.type === 'gmail_sent' &&
                      (() => {
                        const sent = task.structuredResults.records[0] as Record<string, unknown>;
                        return (
                          <div className="mt-2 rounded-xl border border-emerald-500/25 bg-emerald-500/[0.04] p-3 text-xs space-y-1">
                            <div className="font-semibold text-emerald-200">
                              Sent via Official Gmail API
                            </div>
                            <div className="text-zinc-300">
                              To: <span className="font-mono">{String(sent.to ?? '')}</span> · Subject:{' '}
                              <span className="text-white">{String(sent.subject ?? '')}</span>
                            </div>
                            <div className="font-mono text-[11px] text-zinc-400">
                              Message ID: {String(sent.message_id ?? '')}
                              {sent.thread_id ? ` · Thread ID: ${String(sent.thread_id)}` : ''}
                            </div>
                          </div>
                        );
                      })()}

                    {task.status === 'paused' &&
                      Array.isArray(task.structuredResults?.records) &&
                      (() => {
                        const missingQuestions = task.structuredResults.records.filter(
                          (rec) =>
                            rec &&
                            typeof rec === 'object' &&
                            rec.supported !== false &&
                            (rec.action_status === 'missing' ||
                              rec.verification_status === 'failed')
                        );
                        if (missingQuestions.length === 0) return null;
                        const taskDraft = answerDrafts[task.id] ?? {};
                        const hasAnyAnswer = Object.values(taskDraft).some((v) =>
                          Array.isArray(v) ? v.length > 0 : String(v).trim().length > 0
                        );

                        return (
                          <div
                            ref={(el) => {
                              answerPanelRefs.current[task.id] = el;
                            }}
                            className="mt-3 rounded-xl border border-amber-500/25 bg-amber-500/[0.04] p-3.5 space-y-3"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-xs font-semibold text-amber-200">
                                User Input Required — Provide Missing Form Answers
                              </span>
                              <span className="font-mono text-[11px] text-zinc-400">
                                {missingQuestions.filter((q) => Boolean(q.required)).length} required missing
                              </span>
                            </div>

                            <div className="grid gap-3 sm:grid-cols-2">
                              {missingQuestions.map((q, qIdx) => {
                                const label = String(q.title ?? `Question ${qIdx + 1}`);
                                const qType = String(q.question_type ?? 'short_answer');
                                const isRequired = Boolean(q.required);
                                const opts = Array.isArray(q.options)
                                  ? q.options.map((o) => String(o))
                                  : [];
                                const currentVal = taskDraft[label];

                                return (
                                  <div
                                    key={`${task.id}-${String(q.question_id ?? qIdx)}`}
                                    className="rounded-lg border border-white/[0.07] bg-black/30 p-2.5 space-y-2"
                                  >
                                    <div className="flex items-center justify-between gap-2">
                                      <label className="text-xs font-medium text-zinc-100">
                                        {label}
                                      </label>
                                      <span
                                        className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${
                                          isRequired
                                            ? 'bg-rose-500/15 text-rose-300 border border-rose-500/30'
                                            : 'bg-white/[0.04] text-zinc-400 border border-white/10'
                                        }`}
                                      >
                                        {isRequired ? 'Required' : 'Optional'}
                                      </span>
                                    </div>

                                    {opts.length > 0 && qType === 'checkboxes' ? (
                                      <div className="flex flex-wrap gap-1.5">
                                        {opts.map((opt) => {
                                          const checked =
                                            Array.isArray(currentVal) &&
                                            currentVal.includes(opt);
                                          return (
                                            <button
                                              key={opt}
                                              type="button"
                                              disabled={isBusy}
                                              onClick={() =>
                                                toggleCheckboxDraft(task.id, label, opt)
                                              }
                                              className={`rounded-lg border px-2.5 py-1 text-xs transition ${
                                                checked
                                                  ? 'border-emerald-500/50 bg-emerald-500/20 text-emerald-200'
                                                  : 'border-white/10 bg-white/[0.03] text-zinc-300 hover:bg-white/[0.07]'
                                              }`}
                                            >
                                              {opt}
                                            </button>
                                          );
                                        })}
                                      </div>
                                    ) : opts.length > 0 ? (
                                      <div className="flex flex-wrap gap-1.5">
                                        {opts.map((opt) => {
                                          const selected = currentVal === opt;
                                          return (
                                            <button
                                              key={opt}
                                              type="button"
                                              disabled={isBusy}
                                              onClick={() =>
                                                updateAnswerDraft(task.id, label, opt)
                                              }
                                              className={`rounded-lg border px-2.5 py-1 text-xs transition ${
                                                selected
                                                  ? 'border-emerald-500/50 bg-emerald-500/20 text-emerald-200'
                                                  : 'border-white/10 bg-white/[0.03] text-zinc-300 hover:bg-white/[0.07]'
                                              }`}
                                            >
                                              {opt}
                                            </button>
                                          );
                                        })}
                                      </div>
                                    ) : (
                                      <input
                                        type={qType === 'date' ? 'date' : qType === 'time' ? 'time' : 'text'}
                                        disabled={isBusy}
                                        value={typeof currentVal === 'string' ? currentVal : ''}
                                        onChange={(e) =>
                                          updateAnswerDraft(task.id, label, e.target.value)
                                        }
                                        placeholder={`Enter ${label}`}
                                        aria-label={label}
                                        className="w-full rounded-lg border border-white/10 bg-white/[0.04] px-2.5 py-1.5 text-xs text-zinc-100 placeholder:text-zinc-500 focus:border-emerald-500/50 focus:outline-none"
                                      />
                                    )}
                                  </div>
                                );
                              })}
                            </div>

                            <div className="flex items-center justify-end gap-2">
                              <button
                                type="button"
                                disabled={isBusy || !hasAnyAnswer}
                                onClick={() => void submitTaskAnswers(task.id, taskDraft)}
                                className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-3.5 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                              >
                                {isBusy ? (
                                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                                ) : (
                                  <CheckCircle2 className="h-3.5 w-3.5" />
                                )}
                                Submit Answers
                              </button>
                            </div>
                          </div>
                        );
                      })()}

                    <div className="flex flex-wrap items-center gap-4 font-mono text-[11px] text-zinc-500">
                      <span>Created: {new Date(task.createdAt).toLocaleTimeString()}</span>
                      <span>
                        Steps: {task.steps.filter((s) => s.status === 'completed').length}/
                        {task.steps.length}
                      </span>
                      {task.structuredResults && (
                        <span className="text-emerald-300/90">
                          Records: {task.structuredResults.totalExtracted}
                          {task.structuredResults.requestedCount
                            ? `/${task.structuredResults.requestedCount}`
                            : ''}
                        </span>
                      )}
                      {task.durationMs !== undefined && task.durationMs !== null && (
                        <span>Duration: {(task.durationMs / 1000).toFixed(1)}s</span>
                      )}
                    </div>
                  </div>

                  <div className="flex shrink-0 flex-wrap items-center gap-2">
                    {isBusy && <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />}

                    {!task.isPreview && isBackendConnected && task.status === 'queued' && (
                      <>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => void planTask(task.id)}
                          className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.03] px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-white/[0.07] disabled:opacity-40"
                        >
                          <Sparkles className="h-3 w-3 text-emerald-400" />
                          Plan
                        </button>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() => void runTask(task.id)}
                          className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-3 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                        >
                          <Play className="h-3 w-3 fill-current" />
                          Run
                        </button>
                      </>
                    )}

                    {task.status === 'awaiting_approval' &&
                      task.structuredResults?.records?.[0]?.type !== 'gmail_draft' && (
                      <>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() =>
                            void approveTask(
                              task.id,
                              true,
                              task.pendingApprovalStep ?? undefined
                            )
                          }
                          className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-3 py-1.5 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                        >
                          <CheckCircle2 className="h-3.5 w-3.5" />
                          Approve & Resume
                        </button>
                        <button
                          type="button"
                          disabled={isBusy}
                          onClick={() =>
                            void approveTask(
                              task.id,
                              false,
                              task.pendingApprovalStep ?? undefined
                            )
                          }
                          className="inline-flex items-center gap-1.5 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-300 hover:bg-rose-500/20 disabled:opacity-40"
                        >
                          <XCircle className="h-3.5 w-3.5" />
                          Reject
                        </button>
                      </>
                    )}

                    {isActive ? (
                      <button
                        type="button"
                        disabled={isBusy}
                        onClick={() => void cancelTask(task.id)}
                        className="inline-flex items-center gap-1.5 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-300 hover:bg-rose-500/20 disabled:opacity-40"
                      >
                        <Square className="h-3 w-3 fill-current" />
                        Cancel
                      </button>
                    ) : (
                      task.status !== 'awaiting_approval' && (
                        <>
                          {!task.isPreview &&
                            Array.isArray(task.plan?.ordered_steps) &&
                            task.plan.ordered_steps.length > 0 && (
                              <button
                                type="button"
                                disabled={isBusy || !isBackendConnected}
                                onClick={() => void replayTask(task.id)}
                                className="inline-flex items-center gap-1.5 rounded-xl border border-emerald-500/35 bg-emerald-500/15 px-3 py-1.5 text-xs font-semibold text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-40"
                              >
                                {isBusy ? (
                                  <Loader2 className="h-3 w-3 animate-spin" />
                                ) : (
                                  <Play className="h-3 w-3 fill-current" />
                                )}
                                Replay Plan
                              </button>
                            )}
                          <button
                            type="button"
                            disabled={isBusy}
                            onClick={() => void startTask(task.prompt, task.mode)}
                            className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.03] px-3 py-1.5 text-xs font-medium text-zinc-300 hover:bg-white/[0.07] disabled:opacity-40"
                          >
                            <RotateCcw className="h-3 w-3" />
                            Re-run with AI
                          </button>
                          {!task.isPreview &&
                            ['completed', 'partial_success', 'failed', 'paused'].includes(
                              task.status
                            ) && (
                              <button
                                type="button"
                                disabled={isBusy || !isBackendConnected}
                                onClick={() => setTaskToContinue(task)}
                                className="inline-flex items-center gap-1.5 rounded-xl border border-cyan-500/30 bg-cyan-500/12 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-500/20 disabled:opacity-40"
                              >
                                <CornerDownRight className="h-3 w-3" />
                                Continue Task
                              </button>
                            )}
                        </>
                      )
                    )}

                    <button
                      type="button"
                      onClick={() => handleCloneToCommand(task)}
                      className="rounded-xl border border-white/10 bg-white/[0.03] px-3 py-1.5 text-xs font-medium text-zinc-300 hover:bg-white/[0.07]"
                    >
                      Edit
                    </button>

                    {task.status === 'completed' && !task.isPreview && (
                      <button
                        type="button"
                        disabled={
                          isBusy || workflows.some((w) => w.sourceTaskId === task.id)
                        }
                        onClick={() => setTaskToSaveAsWorkflow(task)}
                        className="inline-flex items-center gap-1 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3 py-1.5 text-xs font-medium text-emerald-300 hover:bg-emerald-500/20 disabled:cursor-not-allowed disabled:opacity-50"
                      >
                        <GitBranch className="h-3 w-3" />
                        {workflows.some((w) => w.sourceTaskId === task.id)
                          ? 'Saved as Workflow'
                          : 'Save as Workflow'}
                      </button>
                    )}

                    <button
                      type="button"
                      onClick={() => handleInspect(task)}
                      className="inline-flex items-center gap-1 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3 py-1.5 text-xs font-medium text-emerald-300 hover:bg-emerald-500/20"
                    >
                      Trace
                      <ArrowUpRight className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </GlassCard>

      <SaveAsWorkflowModal
        task={taskToSaveAsWorkflow}
        onClose={() => setTaskToSaveAsWorkflow(null)}
        onSaved={(wf) => setSavedWorkflowBanner(wf)}
      />
      <ContinueTaskModal
        task={taskToContinue}
        busy={Boolean(taskToContinue && busyTaskIds[taskToContinue.id])}
        onClose={() => setTaskToContinue(null)}
        onSubmit={async (tid, cmd) => {
          const res = await continueTask(tid, cmd);
          if (res) {
            setTaskToContinue(null);
          }
        }}
      />
    </div>
  );
};
