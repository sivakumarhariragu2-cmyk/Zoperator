import { useState } from 'react';
import { CornerDownRight, Loader2, Play, X } from 'lucide-react';
import type { TaskRun } from '../../types/zoperator';
import { StatusBadge } from '../ui/StatusBadge';

interface ContinueTaskModalProps {
  task: TaskRun | null;
  busy?: boolean;
  onClose: () => void;
  onSubmit: (taskId: string, command: string) => Promise<void>;
}

export function ContinueTaskModal({
  task,
  busy = false,
  onClose,
  onSubmit,
}: ContinueTaskModalProps) {
  const [command, setCommand] = useState('');
  const [error, setError] = useState<string | null>(null);

  if (!task) return null;

  const extractedCount =
    task.structuredResults?.records?.length ?? task.extractedData?.length ?? 0;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = command.trim();
    if (!trimmed) {
      setError('Please enter a continuation command.');
      return;
    }
    setError(null);
    await onSubmit(task.id, trimmed);
    setCommand('');
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-labelledby="continue-task-title"
    >
      <div className="w-full max-w-lg rounded-2xl border border-emerald-500/25 bg-zinc-950 p-5 shadow-2xl">
        <div className="flex items-start justify-between gap-3 border-b border-white/[0.06] pb-3">
          <div className="flex items-center gap-2">
            <CornerDownRight className="h-4 w-4 text-emerald-400" />
            <h3
              id="continue-task-title"
              className="font-display text-base font-semibold text-white"
            >
              Continue Previous Task
            </h3>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close Continue Task"
            className="rounded-lg p-1 text-zinc-400 hover:bg-white/[0.06] hover:text-white"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="mt-3 rounded-xl border border-white/[0.07] bg-black/40 p-3 space-y-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-mono text-[11px] text-emerald-300">{task.id}</span>
            <StatusBadge
              label={task.status.replace('_', ' ').toUpperCase()}
              tone={
                task.status === 'completed'
                  ? 'emerald'
                  : task.status === 'partial_success'
                  ? 'amber'
                  : 'rose'
              }
            />
          </div>
          <p className="line-clamp-2 text-xs text-zinc-200">{task.prompt}</p>
          <div className="flex flex-wrap items-center gap-3 text-[11px] text-zinc-400">
            <span>{extractedCount} extracted record(s) available</span>
            {task.parentTaskId && (
              <span className="font-mono text-zinc-500">
                Parent: {task.parentTaskId}
              </span>
            )}
          </div>
        </div>

        <form onSubmit={(e) => void handleSubmit(e)} className="mt-4 space-y-3">
          <div>
            <label
              htmlFor="continue-command-input"
              className="block text-xs font-medium text-zinc-300"
            >
              Next Instruction
            </label>
            <textarea
              id="continue-command-input"
              aria-label="Next instruction"
              rows={3}
              value={command}
              onChange={(e) => setCommand(e.target.value)}
              placeholder="e.g. Export to Excel, Filter products under ₹75,000, or Also check Reliance Digital"
              className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/60 px-3 py-2 text-xs text-white placeholder:text-zinc-500 focus:border-emerald-500/50 focus:outline-none"
            />
            {error && <p className="mt-1 text-[11px] text-rose-300">{error}</p>}
          </div>

          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="button"
              onClick={onClose}
              className="rounded-xl border border-white/10 bg-white/[0.03] px-3.5 py-2 text-xs font-medium text-zinc-300 hover:bg-white/[0.07]"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={busy}
              className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-50"
            >
              {busy ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Play className="h-3.5 w-3.5 fill-current" />
              )}
              Run
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
