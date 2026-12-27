import React, { useEffect, useState } from 'react';
import { GitBranch, Loader2 } from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import type { TaskRun, WorkflowTemplate } from '../../types/zoperator';
import { Modal } from '../ui/Modal';

interface SaveAsWorkflowModalProps {
  task: TaskRun | null;
  onClose: () => void;
  onSaved?: (workflow: WorkflowTemplate) => void;
}

function defaultWorkflowName(prompt: string): string {
  const cleaned = prompt.replace(/\s+/g, ' ').trim();
  if (!cleaned) return 'Saved Task Workflow';
  return cleaned.length > 60 ? `${cleaned.slice(0, 57).trim()}...` : cleaned;
}

export const SaveAsWorkflowModal: React.FC<SaveAsWorkflowModalProps> = ({
  task,
  onClose,
  onSaved,
}) => {
  const { saveTaskAsWorkflow } = useOperator();
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [category, setCategory] = useState('Operations');
  const [executionMode, setExecutionMode] = useState<'ai_plan' | 'replay_steps'>('ai_plan');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const hasExecutablePlan = Boolean(
    task?.plan?.ordered_steps && task.plan.ordered_steps.length > 0
  );

  useEffect(() => {
    if (task) {
      setName(defaultWorkflowName(task.prompt));
      setDescription(task.plan?.task_objective ?? '');
      setCategory('Operations');
      setExecutionMode(
        task.plan?.ordered_steps && task.plan.ordered_steps.length > 0
          ? 'replay_steps'
          : 'ai_plan'
      );
      setError(null);
    }
  }, [task]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!task) return;
    if (!name.trim()) {
      setError('Workflow name is required.');
      return;
    }

    setSaving(true);
    setError(null);
    try {
      const created = await saveTaskAsWorkflow(task.id, {
        name: name.trim(),
        description: description.trim(),
        category,
        executionMode,
      });
      if (!created) {
        setError('Unable to save workflow from this task. It may already be saved.');
        return;
      }
      onSaved?.(created);
      onClose();
    } finally {
      setSaving(false);
    }
  };

  return (
    <Modal
      open={Boolean(task)}
      onClose={() => !saving && onClose()}
      title="Save as Workflow"
      subtitle="Convert this completed task and its validated plan into a reusable workflow."
      maxWidthClass="max-w-md"
    >
      {task && (
        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
          {error && (
            <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              {error}
            </div>
          )}

          <div className="rounded-xl border border-white/[0.08] bg-black/30 p-3 text-xs space-y-1">
            <div className="font-mono text-[11px] text-emerald-300">Source: {task.id}</div>
            <p className="line-clamp-2 text-zinc-300">{task.prompt}</p>
          </div>

          <label className="block">
            <span className="text-xs font-medium text-zinc-300">Workflow Name</span>
            <input
              type="text"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Enter workflow name"
              className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
            />
          </label>

          <label className="block">
            <span className="text-xs font-medium text-zinc-300">Category</span>
            <select
              value={category}
              onChange={(e) => setCategory(e.target.value)}
              className="mt-1.5 w-full rounded-xl border border-white/10 bg-[#0b0f0d] px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
            >
              <option value="Operations">Operations</option>
              <option value="Data Extraction">Data Extraction</option>
              <option value="QA & Monitoring">QA & Monitoring</option>
              <option value="Research">Research</option>
            </select>
          </label>

          <label className="block">
            <span className="text-xs font-medium text-zinc-300">Execution Mode</span>
            <select
              aria-label="Execution Mode"
              value={executionMode}
              onChange={(e) =>
                setExecutionMode(e.target.value as 'ai_plan' | 'replay_steps')
              }
              className="mt-1.5 w-full rounded-xl border border-white/10 bg-[#0b0f0d] px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
            >
              {hasExecutablePlan && (
                <option value="replay_steps">
                  Replay Saved Steps ({task.plan?.ordered_steps.length} steps)
                </option>
              )}
              <option value="ai_plan">AI Plan (Gemini / Groq)</option>
            </select>
          </label>

          <label className="block">
            <span className="text-xs font-medium text-zinc-300">Description</span>
            <textarea
              rows={2}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Optional summary of what this workflow automates"
              className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
            />
          </label>

          <div className="flex justify-end gap-2 pt-1">
            <button
              type="button"
              disabled={saving}
              onClick={onClose}
              className="rounded-xl border border-white/10 px-4 py-2 text-xs font-medium text-zinc-300 hover:bg-white/[0.05] disabled:opacity-40"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={saving}
              className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-60"
            >
              {saving ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <GitBranch className="h-3.5 w-3.5" />
              )}
              Save Workflow
            </button>
          </div>
        </form>
      )}
    </Modal>
  );
};
