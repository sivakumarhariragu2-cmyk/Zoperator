import React, { useState } from 'react';
import { ArrowUpRight, CheckCircle2, CornerDownRight, Download, FileBarChart2, GitBranch, Loader2, Play, Trash2 } from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import type { TaskRun, WorkflowTemplate } from '../../types/zoperator';
import { EmptyState } from '../ui/EmptyState';
import { GlassCard } from '../ui/GlassCard';
import { Modal } from '../ui/Modal';
import { StatusBadge } from '../ui/StatusBadge';
import { SaveAsWorkflowModal } from '../workflows/SaveAsWorkflowModal';
import { ContinueTaskModal } from '../modals/ContinueTaskModal';

export const ReportsHistoryView: React.FC = () => {
  const {
    tasks,
    workflows,
    busyTaskIds,
    deleteTask,
    replayTask,
    continueTask,
    setActiveTaskId,
    setActiveSection,
    systemHealth,
  } = useOperator();
  const [taskToDelete, setTaskToDelete] = useState<TaskRun | null>(null);
  const [taskToSaveAsWorkflow, setTaskToSaveAsWorkflow] = useState<TaskRun | null>(null);
  const [taskToContinue, setTaskToContinue] = useState<TaskRun | null>(null);
  const [savedWorkflowBanner, setSavedWorkflowBanner] = useState<WorkflowTemplate | null>(null);

  const exportJson = () => {
    const blob = new Blob([JSON.stringify(tasks, null, 2)], {
      type: 'application/json',
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `z-operator-report-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const handleConfirmDelete = async () => {
    if (!taskToDelete) return;
    try {
      await deleteTask(taskToDelete.id);
      setTaskToDelete(null);
    } catch {
      // Error toast already handled by OperatorContext
    }
  };

  const completed = tasks.filter((t) => t.status === 'completed').length;
  const failed = tasks.filter((t) => t.status === 'failed').length;
  const previewOnlyCount = tasks.filter((t) => t.isPreview).length;

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="font-display text-2xl font-bold text-white">Reports & History</h1>
          <p className="mt-1 text-sm text-zinc-400">
            Auditable execution logs and downloadable session reports.
          </p>
        </div>

        <button
          type="button"
          onClick={exportJson}
          disabled={tasks.length === 0}
          className="inline-flex items-center gap-2 self-start rounded-xl border border-emerald-500/30 bg-emerald-500/12 px-4 py-2 text-xs font-semibold text-emerald-200 transition-colors hover:bg-emerald-500/20 disabled:cursor-not-allowed disabled:opacity-40"
        >
          <Download className="h-3.5 w-3.5" />
          Export JSON Report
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

      {tasks.length === 0 ? (
        <GlassCard>
          <EmptyState
            icon={FileBarChart2}
            title="No historical reports yet"
            description="Completed and failed task runs will appear here with exportable audit trails once executed."
            action={
              <button
                type="button"
                onClick={() => setActiveSection('dashboard')}
                className="rounded-xl border border-emerald-500/30 bg-emerald-500/12 px-4 py-2 text-xs font-medium text-emerald-300 hover:bg-emerald-500/20"
              >
                Go to Dashboard
              </button>
            }
          />
        </GlassCard>
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-3">
            <GlassCard className="p-4">
              <div className="text-xs text-zinc-400">Recorded Runs</div>
              <div className="mt-1 font-display text-2xl font-bold text-white">{tasks.length}</div>
            </GlassCard>
            <GlassCard className="p-4">
              <div className="text-xs text-zinc-400">Verified Completed</div>
              <div className="mt-1 font-display text-2xl font-bold text-emerald-300">
                {completed}
              </div>
            </GlassCard>
            <GlassCard className="p-4">
              <div className="text-xs text-zinc-400">Failed / Preview</div>
              <div className="mt-1 font-display text-2xl font-bold text-white">
                {failed} <span className="text-xs font-normal text-zinc-500">({previewOnlyCount} preview)</span>
              </div>
            </GlassCard>
          </div>

          <GlassCard className="overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-white/[0.06] bg-white/[0.02] text-[11px] uppercase tracking-wider text-zinc-400">
                  <tr>
                    <th className="px-4 py-3 font-semibold">Run ID</th>
                    <th className="px-4 py-3 font-semibold">Command</th>
                    <th className="px-4 py-3 font-semibold">Status</th>
                    <th className="px-4 py-3 font-semibold">Origin</th>
                    <th className="px-4 py-3 font-semibold">Timestamp</th>
                    <th className="px-4 py-3 text-right font-semibold">Actions</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/[0.05]">
                  {tasks.map((task) => {
                    const isDeleting = Boolean(busyTaskIds[task.id]);
                    const canReplay =
                      !task.isPreview &&
                      Array.isArray(task.plan?.ordered_steps) &&
                      task.plan.ordered_steps.length > 0 &&
                      task.status !== 'running' &&
                      task.status !== 'planning' &&
                      task.status !== 'queued';
                    return (
                      <tr key={task.id} className="hover:bg-white/[0.02]">
                        <td className="px-4 py-3 font-mono text-zinc-300">
                          <div>{task.id}</div>
                          {task.parentTaskId && (
                            <div className="mt-0.5 text-[10px] text-emerald-300/90">
                              Replayed from {task.parentTaskId}
                            </div>
                          )}
                        </td>
                        <td className="max-w-md truncate px-4 py-3 text-zinc-100">{task.prompt}</td>
                        <td className="px-4 py-3">
                          <StatusBadge
                            label={task.status.toUpperCase()}
                            tone={
                              task.status === 'completed'
                                ? 'emerald'
                                : task.status === 'failed'
                                ? 'rose'
                                : 'neutral'
                            }
                          />
                        </td>
                        <td className="px-4 py-3">
                          {task.isPreview ? (
                            <StatusBadge label="UI Preview" tone="amber" />
                          ) : (
                            <StatusBadge label="FastAPI" tone="emerald" />
                          )}
                        </td>
                        <td className="px-4 py-3 font-mono text-zinc-400">
                          {new Date(task.createdAt).toLocaleString()}
                        </td>
                        <td className="px-4 py-3 text-right">
                          <div className="inline-flex items-center justify-end gap-1">
                            {canReplay && (
                              <button
                                type="button"
                                disabled={isDeleting || systemHealth.status !== 'connected'}
                                onClick={async () => {
                                  const res = await replayTask(task.id);
                                  if (res) {
                                    setActiveTaskId(res.replayTaskId);
                                    setActiveSection('task-centre');
                                  }
                                }}
                                title="Replay Stored Plan"
                                aria-label="Replay Plan"
                                className="inline-flex h-7 items-center gap-1 rounded-lg border border-emerald-500/30 bg-emerald-500/15 px-2 text-[11px] font-medium text-emerald-200 transition-colors hover:bg-emerald-500/25 disabled:cursor-not-allowed disabled:opacity-40"
                              >
                                {isDeleting ? (
                                  <Loader2 className="h-3 w-3 animate-spin" />
                                ) : (
                                  <Play className="h-3 w-3 fill-current" />
                                )}
                                Replay Plan
                              </button>
                            )}
                            {!task.isPreview &&
                              ['completed', 'partial_success', 'failed', 'paused'].includes(
                                task.status
                              ) && (
                                <button
                                  type="button"
                                  disabled={isDeleting || systemHealth.status !== 'connected'}
                                  onClick={() => setTaskToContinue(task)}
                                  title="Continue Previous Task"
                                  aria-label="Continue Task"
                                  className="inline-flex h-7 items-center gap-1 rounded-lg border border-cyan-500/30 bg-cyan-500/12 px-2 text-[11px] font-medium text-cyan-200 transition-colors hover:bg-cyan-500/20 disabled:cursor-not-allowed disabled:opacity-40"
                                >
                                  <CornerDownRight className="h-3 w-3" />
                                  Continue Task
                                </button>
                              )}
                            {task.status === 'completed' && !task.isPreview && (
                              <button
                                type="button"
                                disabled={
                                  isDeleting ||
                                  workflows.some((w) => w.sourceTaskId === task.id)
                                }
                                onClick={() => setTaskToSaveAsWorkflow(task)}
                                title={
                                  workflows.some((w) => w.sourceTaskId === task.id)
                                    ? 'Already saved as Workflow'
                                    : 'Save as Workflow'
                                }
                                aria-label="Save as Workflow"
                                className="inline-flex h-7 items-center gap-1 rounded-lg border border-emerald-500/25 bg-emerald-500/10 px-2 text-[11px] font-medium text-emerald-300 transition-colors hover:bg-emerald-500/20 disabled:cursor-not-allowed disabled:opacity-40"
                              >
                                <GitBranch className="h-3 w-3" />
                                {workflows.some((w) => w.sourceTaskId === task.id)
                                  ? 'Saved'
                                  : 'Save as Workflow'}
                              </button>
                            )}
                            <button
                              type="button"
                              disabled={isDeleting}
                              onClick={() => setTaskToDelete(task)}
                              title="Delete Task"
                              aria-label="Delete Task"
                              className="inline-flex h-7 w-7 items-center justify-center rounded-lg border border-transparent text-zinc-400 transition-colors hover:border-rose-500/30 hover:bg-rose-500/10 hover:text-rose-300 disabled:cursor-not-allowed disabled:opacity-40"
                            >
                              {isDeleting ? (
                                <Loader2 className="h-3.5 w-3.5 animate-spin" />
                              ) : (
                                <Trash2 className="h-3.5 w-3.5" />
                              )}
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </GlassCard>
        </>
      )}

      <Modal
        open={Boolean(taskToDelete)}
        onClose={() => {
          if (taskToDelete && busyTaskIds[taskToDelete.id]) return;
          setTaskToDelete(null);
        }}
        title="Delete Task Record"
        subtitle="This permanently removes the task and its associated execution history."
        maxWidthClass="max-w-md"
      >
        {taskToDelete && (
          <div className="space-y-4">
            <div className="rounded-xl border border-white/[0.08] bg-black/30 p-3 text-xs space-y-1">
              <div className="font-mono text-[11px] text-zinc-400">{taskToDelete.id}</div>
              <p className="line-clamp-3 text-zinc-100">{taskToDelete.prompt}</p>
            </div>
            <div className="flex items-center justify-end gap-2">
              <button
                type="button"
                disabled={Boolean(busyTaskIds[taskToDelete.id])}
                onClick={() => setTaskToDelete(null)}
                className="rounded-xl border border-white/10 bg-white/[0.03] px-3.5 py-2 text-xs font-medium text-zinc-300 hover:bg-white/[0.08] disabled:opacity-40"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={Boolean(busyTaskIds[taskToDelete.id])}
                onClick={() => void handleConfirmDelete()}
                className="inline-flex items-center gap-1.5 rounded-xl bg-rose-500 px-3.5 py-2 text-xs font-semibold text-white hover:bg-rose-400 disabled:opacity-40"
              >
                {busyTaskIds[taskToDelete.id] ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Trash2 className="h-3.5 w-3.5" />
                )}
                Delete Task
              </button>
            </div>
          </div>
        )}
      </Modal>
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
            setActiveTaskId(res.continuationTaskId);
            setActiveSection('task-centre');
          }
        }}
      />
    </div>
  );
};
