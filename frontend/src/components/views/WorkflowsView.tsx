import React, { useMemo, useState } from 'react';
import {
  ArrowUpRight,
  Calendar,
  Clock,
  Edit3,
  GitBranch,
  History,
  Loader2,
  Play,
  Plus,
  Trash2,
  Zap,
} from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import type {
  WorkflowParameterDef,
  WorkflowRunResult,
  WorkflowStepDef,
  WorkflowTemplate,
} from '../../types/zoperator';
import { EmptyState } from '../ui/EmptyState';
import { GlassCard } from '../ui/GlassCard';
import { Modal } from '../ui/Modal';
import { StatusBadge } from '../ui/StatusBadge';
import { WorkflowRunHistoryModal } from '../workflows/WorkflowRunHistoryModal';

const CATEGORIES: Array<'All' | 'Data Extraction' | 'QA & Monitoring' | 'Operations' | 'Research'> =
  ['All', 'Data Extraction', 'QA & Monitoring', 'Operations', 'Research'];

const PLACEHOLDER_REGEX = /\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}/g;

function normalizeParamValue(raw: string): string {
  const trimmed = raw.trim();
  const mdMatch = trimmed.match(
    /^\[[^\]]*\]\(\s*((?:https?|file):\/\/[^)\s]+)(?:\s+["'][^"']*["'])?\s*\)$/i
  );
  if (mdMatch) return mdMatch[1].trim();
  const angleMatch = trimmed.match(/^<\s*((?:https?|file):\/\/[^>\s]+)\s*>$/i);
  if (angleMatch) return angleMatch[1].trim();
  return trimmed;
}

function extractPlaceholders(template: string): string[] {
  const seen = new Set<string>();
  const matches = template.matchAll(PLACEHOLDER_REGEX);
  for (const m of matches) {
    if (m[1]) seen.add(m[1]);
  }
  return Array.from(seen);
}

function resolveWorkflowParams(wf: WorkflowTemplate): WorkflowParameterDef[] {
  const declared = wf.parameters ?? [];
  const byName = new Map(declared.map((p) => [p.name, p]));
  for (const key of extractPlaceholders(wf.promptTemplate)) {
    if (!byName.has(key)) {
      byName.set(key, {
        name: key,
        label: key,
        defaultValue: '',
        required: true,
      });
    }
  }
  return Array.from(byName.values());
}

export const WorkflowsView: React.FC = () => {
  const {
    tasks,
    workflows,
    busyWorkflowIds,
    createWorkflow,
    updateWorkflow,
    deleteWorkflow,
    runWorkflow,
    setCommandDraft,
    setActiveTaskId,
    setActiveSection,
    systemHealth,
  } = useOperator();

  const [category, setCategory] = useState<string>('All');
  const [formOpen, setFormOpen] = useState(false);
  const [editingWorkflow, setEditingWorkflow] = useState<WorkflowTemplate | null>(null);
  const [workflowToDelete, setWorkflowToDelete] = useState<WorkflowTemplate | null>(null);
  const [workflowToRun, setWorkflowToRun] = useState<WorkflowTemplate | null>(null);
  const [workflowForHistory, setWorkflowForHistory] = useState<WorkflowTemplate | null>(null);
  const [runParamValues, setRunParamValues] = useState<Record<string, string>>({});
  const [runParamError, setRunParamError] = useState<string | null>(null);
  const [lastRun, setLastRun] = useState<{ workflowName: string; result: WorkflowRunResult } | null>(
    null
  );

  // Create/Edit form state
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [wfCategory, setWfCategory] = useState('Operations');
  const [executionMode, setExecutionMode] = useState<'ai_plan' | 'replay_steps'>('ai_plan');
  const [promptTemplate, setPromptTemplate] = useState('');
  const [schedule, setSchedule] = useState('On-Demand');
  const [estimatedDuration, setEstimatedDuration] = useState('~45s');
  const [parameters, setParameters] = useState<WorkflowParameterDef[]>([]);
  const [draftSteps, setDraftSteps] = useState<WorkflowStepDef[]>([]);
  const [sourceTaskId, setSourceTaskId] = useState<string | null>(null);
  const [formError, setFormError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const isBackendConnected = systemHealth.status === 'connected';
  const completedTasksWithPlans = useMemo(
    () =>
      tasks.filter(
        (t) =>
          !t.isPreview &&
          t.status === 'completed' &&
          Array.isArray(t.plan?.ordered_steps) &&
          t.plan.ordered_steps.length > 0
      ),
    [tasks]
  );

  const filtered = useMemo(
    () => workflows.filter((w) => category === 'All' || w.category === category),
    [category, workflows]
  );

  const openCreateModal = () => {
    setEditingWorkflow(null);
    setName('');
    setDescription('');
    setWfCategory('Operations');
    setExecutionMode('ai_plan');
    setPromptTemplate('');
    setSchedule('On-Demand');
    setEstimatedDuration('~45s');
    setParameters([]);
    setDraftSteps([]);
    setSourceTaskId(null);
    setFormError(null);
    setFormOpen(true);
  };

  const openEditModal = (wf: WorkflowTemplate) => {
    setEditingWorkflow(wf);
    setName(wf.name);
    setDescription(wf.description ?? '');
    setWfCategory(wf.category || 'Operations');
    setExecutionMode(wf.executionMode === 'replay_steps' ? 'replay_steps' : 'ai_plan');
    setPromptTemplate(wf.promptTemplate);
    setSchedule(wf.schedule ?? 'On-Demand');
    setEstimatedDuration(wf.estimatedDuration || '~45s');
    setParameters(wf.parameters ?? []);
    setDraftSteps(wf.steps ?? []);
    setSourceTaskId(wf.sourceTaskId ?? null);
    setFormError(null);
    setFormOpen(true);
  };

  const handleImportStepsFromTask = (taskId: string) => {
    const picked = completedTasksWithPlans.find((t) => t.id === taskId);
    if (!picked || !picked.plan?.ordered_steps?.length) return;
    const hasUrlParam =
      parameters.some((p) => p.name.trim() === 'url') ||
      extractPlaceholders(promptTemplate).includes('url');
    const mapped: WorkflowStepDef[] = picked.plan.ordered_steps.map((s) => {
      const rawTarget = (s.target_description || '').trim();
      const shouldParamUrl =
        hasUrlParam &&
        s.action_type === 'navigate' &&
        /^https?:\/\//i.test(rawTarget);
      const resolvedTarget = shouldParamUrl ? '{{url}}' : s.target_description;
      const rawInstruction = s.expected_outcome || s.target_description;
      const resolvedInstruction =
        shouldParamUrl && rawTarget
          ? rawInstruction.split(rawTarget).join('{{url}}')
          : rawInstruction;
      return {
        id: `s${s.step_number}`,
        title: (resolvedTarget || s.action_type).slice(0, 255),
        actionType: s.action_type,
        instruction: resolvedInstruction,
        target: resolvedTarget,
        value: s.input_value ?? null,
      };
    });
    setDraftSteps(mapped);
    setSourceTaskId(picked.id);
    if (!promptTemplate.trim()) {
      setPromptTemplate(picked.prompt);
    }
    setFormError(null);
  };

  const syncParametersFromPrompt = () => {
    const keys = extractPlaceholders(promptTemplate);
    if (keys.length === 0) return;
    setParameters((prev) => {
      const existing = new Map(prev.map((p) => [p.name, p]));
      for (const k of keys) {
        if (!existing.has(k)) {
          existing.set(k, { name: k, label: k, defaultValue: '', required: true });
        }
      }
      return Array.from(existing.values());
    });
    if (keys.includes('url')) {
      setDraftSteps((prev) =>
        prev.map((s) => {
          if (
            s.actionType === 'navigate' &&
            s.target &&
            /^https?:\/\//i.test(s.target.trim())
          ) {
            const oldUrl = s.target.trim();
            return {
              ...s,
              target: '{{url}}',
              instruction: s.instruction.split(oldUrl).join('{{url}}'),
            };
          }
          return s;
        })
      );
    }
  };

  const handleLoadInDashboard = (wf: WorkflowTemplate) => {
    setCommandDraft(wf.promptTemplate);
    setActiveSection('dashboard');
  };

  const handleSaveWorkflow = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim() || !promptTemplate.trim()) {
      setFormError('Workflow name and prompt instruction are required.');
      return;
    }
    if (executionMode === 'replay_steps' && draftSteps.length === 0) {
      setFormError(
        "Replay Saved Steps requires a valid stored execution plan. Import a completed task's plan below, use Save as Workflow from Task Centre, or switch to AI Plan mode."
      );
      return;
    }

    setSaving(true);
    setFormError(null);
    const cleanParams = parameters
      .filter((p) => p.name.trim())
      .map((p) => ({
        name: p.name.trim(),
        label: (p.label || p.name).trim(),
        defaultValue: p.defaultValue?.trim() || null,
        required: Boolean(p.required),
      }));

    try {
      if (editingWorkflow) {
        const updated = await updateWorkflow(editingWorkflow.id, {
          name: name.trim(),
          description: description.trim(),
          category: wfCategory,
          executionMode,
          schedule: schedule.trim() || null,
          estimatedDuration: estimatedDuration.trim() || '~45s',
          promptTemplate: promptTemplate.trim(),
          parameters: cleanParams,
          steps: draftSteps,
          sourceTaskId,
        });
        if (!updated) {
          setFormError('Unable to update workflow. Verify backend connectivity and inputs.');
          return;
        }
      } else {
        const created = await createWorkflow({
          name: name.trim(),
          description: description.trim(),
          category: wfCategory,
          executionMode,
          schedule: schedule.trim() || 'On-Demand',
          estimatedDuration: estimatedDuration.trim() || '~45s',
          promptTemplate: promptTemplate.trim(),
          parameters: cleanParams,
          steps: draftSteps,
          sourceTaskId,
        });
        if (!created) {
          setFormError('Unable to save workflow. Verify backend connectivity and inputs.');
          return;
        }
      }
      setFormOpen(false);
    } finally {
      setSaving(false);
    }
  };

  const executeWorkflowNow = async (wf: WorkflowTemplate, params: Record<string, string>) => {
    const result = await runWorkflow(wf.id, { parameters: params });
    if (result) {
      setLastRun({ workflowName: wf.name, result });
      setWorkflowToRun(null);
      setRunParamError(null);
    }
  };

  const handleRunNowClick = (wf: WorkflowTemplate) => {
    const effectiveParams = resolveWorkflowParams(wf);
    if (effectiveParams.length > 0) {
      const initialValues: Record<string, string> = {};
      for (const p of effectiveParams) {
        initialValues[p.name] = p.defaultValue ?? '';
      }
      setRunParamValues(initialValues);
      setRunParamError(null);
      setWorkflowToRun(wf);
      return;
    }
    void executeWorkflowNow(wf, {});
  };

  const handleConfirmRunWithParams = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!workflowToRun) return;
    const effectiveParams = resolveWorkflowParams(workflowToRun);
    const normalizedParams: Record<string, string> = {};
    for (const p of effectiveParams) {
      const val = normalizeParamValue(runParamValues[p.name] ?? '');
      if (p.required && !val) {
        setRunParamError(`Parameter "${p.label || p.name}" is required.`);
        return;
      }
      if (val) {
        normalizedParams[p.name] = val;
      }
    }
    await executeWorkflowNow(workflowToRun, normalizedParams);
  };

  const handleConfirmDelete = async () => {
    if (!workflowToDelete) return;
    const ok = await deleteWorkflow(workflowToDelete.id);
    if (ok) {
      setWorkflowToDelete(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="font-display text-2xl font-bold text-white">Workflows</h1>
          <p className="mt-1 text-sm text-zinc-400">
            Persisted automation playbooks ready for parameterized dispatch via TaskOrchestrator.
          </p>
        </div>

        <button
          type="button"
          onClick={openCreateModal}
          disabled={!isBackendConnected}
          className="inline-flex items-center gap-2 self-start rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 transition-colors hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-50"
        >
          <Plus className="h-3.5 w-3.5" />
          Create Workflow
        </button>
      </div>

      {/* Latest Workflow Execution Banner */}
      {lastRun && (
        <GlassCard className="border-emerald-500/30 bg-emerald-500/[0.06] p-4">
          <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-semibold text-white">{lastRun.workflowName}</span>
                <StatusBadge
                  label={lastRun.result.status}
                  tone={
                    lastRun.result.status === 'completed'
                      ? 'emerald'
                      : lastRun.result.status === 'failed'
                      ? 'rose'
                      : 'amber'
                  }
                />
                <span className="font-mono text-[11px] text-zinc-400">
                  {lastRun.result.taskId}
                </span>
              </div>
              <p className="text-xs text-zinc-300">{lastRun.result.renderedPrompt}</p>
              {lastRun.result.task.errorMessage && (
                <p className="text-xs text-rose-300">{lastRun.result.task.errorMessage}</p>
              )}
            </div>

            <button
              type="button"
              onClick={() => {
                setActiveTaskId(lastRun.result.taskId);
                setActiveSection('task-centre');
              }}
              className="inline-flex shrink-0 items-center gap-1.5 rounded-xl border border-emerald-500/35 bg-emerald-500/15 px-3.5 py-2 text-xs font-semibold text-emerald-200 transition-colors hover:bg-emerald-500/25"
            >
              Open in Task Centre
              <ArrowUpRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </GlassCard>
      )}

      {/* Category Filter */}
      <div className="flex flex-wrap gap-2">
        {CATEGORIES.map((cat) => (
          <button
            key={cat}
            type="button"
            onClick={() => setCategory(cat)}
            className={`rounded-xl px-3.5 py-1.5 text-xs font-medium transition-colors ${
              category === cat
                ? 'border border-emerald-500/35 bg-emerald-500/18 text-emerald-200'
                : 'border border-white/[0.07] bg-white/[0.02] text-zinc-400 hover:bg-white/[0.05] hover:text-zinc-200'
            }`}
          >
            {cat}
          </button>
        ))}
      </div>

      {/* Empty State or Workflow Cards */}
      {workflows.length === 0 ? (
        <GlassCard>
          <EmptyState
            icon={GitBranch}
            title="No workflows saved yet"
            description={
              isBackendConnected
                ? 'Create a reusable automation workflow to save prompts, parameters, and run them with one click.'
                : 'Backend is offline. Connect FastAPI to load and persist workflows.'
            }
            action={
              isBackendConnected ? (
                <button
                  type="button"
                  onClick={openCreateModal}
                  className="inline-flex items-center gap-2 rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-emerald-400"
                >
                  <Plus className="h-3.5 w-3.5" />
                  Create Workflow
                </button>
              ) : undefined
            }
          />
        </GlassCard>
      ) : filtered.length === 0 ? (
        <GlassCard>
          <EmptyState
            icon={GitBranch}
            title={`No workflows in ${category}`}
            description="Switch back to All categories or create a new workflow in this category."
            action={
              <button
                type="button"
                onClick={() => setCategory('All')}
                className="rounded-xl border border-emerald-500/30 bg-emerald-500/12 px-4 py-2 text-xs font-medium text-emerald-300 hover:bg-emerald-500/20"
              >
                Show All Categories
              </button>
            }
          />
        </GlassCard>
      ) : (
        <div className="grid gap-5 md:grid-cols-2 xl:grid-cols-3">
          {filtered.map((wf) => {
            const isBusy = Boolean(busyWorkflowIds[wf.id]);
            const effectiveParams = resolveWorkflowParams(wf);
            return (
              <GlassCard key={wf.id} className="flex flex-col justify-between p-5">
                <div>
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-emerald-500/25 bg-emerald-500/10 text-emerald-300">
                        <GitBranch className="h-4 w-4" />
                      </div>
                      <span className="text-[11px] font-medium text-emerald-300">
                        {wf.category}
                      </span>
                    </div>
                    <div className="flex items-center gap-1">
                      {(wf.runCount ?? 0) > 0 && (
                        <StatusBadge label={`${wf.runCount} runs`} tone="neutral" />
                      )}
                      <button
                        type="button"
                        onClick={() => setWorkflowForHistory(wf)}
                        disabled={!isBackendConnected}
                        title="Run History"
                        aria-label={`History ${wf.name}`}
                        className="rounded-lg p-1.5 text-zinc-400 transition-colors hover:bg-emerald-500/15 hover:text-emerald-300 disabled:opacity-40"
                      >
                        <History className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        onClick={() => openEditModal(wf)}
                        disabled={isBusy || !isBackendConnected}
                        title="Edit Workflow"
                        aria-label={`Edit ${wf.name}`}
                        className="rounded-lg p-1.5 text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-white disabled:opacity-40"
                      >
                        <Edit3 className="h-3.5 w-3.5" />
                      </button>
                      <button
                        type="button"
                        onClick={() => setWorkflowToDelete(wf)}
                        disabled={isBusy || !isBackendConnected}
                        title="Delete Workflow"
                        aria-label={`Delete ${wf.name}`}
                        className="rounded-lg p-1.5 text-zinc-400 transition-colors hover:bg-rose-500/15 hover:text-rose-300 disabled:opacity-40"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>

                  <h3 className="mt-3.5 font-display text-base font-semibold text-white">
                    {wf.name}
                  </h3>
                  <div className="mt-1.5 flex flex-wrap items-center gap-1.5">
                    <StatusBadge
                      label={
                        wf.executionMode === 'replay_steps' ? 'Replay Saved Steps' : 'AI Plan'
                      }
                      tone={wf.executionMode === 'replay_steps' ? 'emerald' : 'neutral'}
                    />
                  </div>
                  <p className="mt-1.5 text-xs leading-relaxed text-zinc-400">
                    {wf.description || 'Reusable browser automation playbook.'}
                  </p>

                  {effectiveParams.length > 0 && (
                    <div className="mt-3 flex flex-wrap gap-1.5">
                      {effectiveParams.map((p) => (
                        <span
                          key={p.name}
                          className="rounded-md border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 font-mono text-[10px] text-emerald-300"
                        >
                          {`{{${p.name}}}`}
                        </span>
                      ))}
                    </div>
                  )}

                  {/* Step or Prompt Preview */}
                  <div className="mt-4 space-y-1.5 rounded-xl border border-white/[0.06] bg-black/30 p-3">
                    {wf.steps.length > 0 ? (
                      wf.steps.map((step, i) => (
                        <div key={step.id} className="flex items-center gap-2 text-[11px]">
                          <span className="font-mono text-emerald-400">{i + 1}.</span>
                          <span className="truncate text-zinc-200">{step.title}</span>
                        </div>
                      ))
                    ) : (
                      <p className="line-clamp-2 font-mono text-[11px] text-zinc-300">
                        {wf.promptTemplate}
                      </p>
                    )}
                  </div>
                </div>

                <div className="mt-5 flex items-center justify-between gap-2 border-t border-white/[0.06] pt-3.5">
                  <div className="flex items-center gap-3 font-mono text-[11px] text-zinc-500">
                    <span className="inline-flex items-center gap-1">
                      <Calendar className="h-3 w-3" />
                      {wf.schedule ?? 'On-Demand'}
                    </span>
                    <span className="inline-flex items-center gap-1">
                      <Clock className="h-3 w-3" />
                      {wf.estimatedDuration}
                    </span>
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => handleLoadInDashboard(wf)}
                      className="inline-flex items-center gap-1 rounded-xl border border-white/10 bg-white/[0.03] px-2.5 py-1.5 text-xs font-medium text-zinc-300 transition-colors hover:bg-white/[0.08] hover:text-white"
                    >
                      Load
                    </button>
                    <button
                      type="button"
                      onClick={() => handleRunNowClick(wf)}
                      disabled={isBusy || !isBackendConnected}
                      className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-3 py-1.5 text-xs font-semibold text-zinc-950 transition-colors hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                      {isBusy ? (
                        <Loader2 className="h-3 w-3 animate-spin" />
                      ) : (
                        <Play className="h-3 w-3 fill-current" />
                      )}
                      {isBusy ? 'Running…' : 'Run Now'}
                    </button>
                  </div>
                </div>
              </GlassCard>
            );
          })}
        </div>
      )}

      {/* Create / Edit Workflow Modal */}
      <Modal
        open={formOpen}
        onClose={() => !saving && setFormOpen(false)}
        title={editingWorkflow ? 'Edit Workflow Playbook' : 'Create Workflow Playbook'}
        subtitle="Save a reusable automation prompt and optional runtime parameters."
      >
        <form onSubmit={(e) => void handleSaveWorkflow(e)} className="space-y-4">
          {formError && (
            <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
              {formError}
            </div>
          )}

          <label className="block">
            <span className="text-xs font-medium text-zinc-300">Workflow Name</span>
            <input
              type="text"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g., Flipkart Top 5 Product Search"
              className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
            />
          </label>

          <div className="grid gap-3 sm:grid-cols-3">
            <label className="block">
              <span className="text-xs font-medium text-zinc-300">Category</span>
              <select
                value={wfCategory}
                onChange={(e) => setWfCategory(e.target.value)}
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
                onChange={(e) => {
                  setExecutionMode(e.target.value as 'ai_plan' | 'replay_steps');
                  setFormError(null);
                }}
                className="mt-1.5 w-full rounded-xl border border-white/10 bg-[#0b0f0d] px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
              >
                <option value="ai_plan">AI Plan (Gemini / Groq)</option>
                <option value="replay_steps">Replay Saved Steps</option>
              </select>
            </label>

            <label className="block">
              <span className="text-xs font-medium text-zinc-300">Schedule Label</span>
              <input
                type="text"
                value={schedule}
                onChange={(e) => setSchedule(e.target.value)}
                placeholder="On-Demand"
                className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
              />
            </label>

            <label className="block">
              <span className="text-xs font-medium text-zinc-300">Est. Duration</span>
              <input
                type="text"
                value={estimatedDuration}
                onChange={(e) => setEstimatedDuration(e.target.value)}
                placeholder="~45s"
                className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
              />
            </label>
          </div>

          {executionMode === 'replay_steps' && (
            <div className="space-y-2 rounded-xl border border-white/[0.08] bg-black/25 p-3">
              <div className="flex items-center justify-between gap-2">
                <span className="text-xs font-medium text-zinc-300">
                  Stored Execution Plan
                </span>
                <span className="font-mono text-[11px] text-emerald-300">
                  {draftSteps.length} step(s)
                </span>
              </div>

              {completedTasksWithPlans.length > 0 && (
                <select
                  aria-label="Import Plan from Completed Task"
                  value={sourceTaskId ?? ''}
                  onChange={(e) => handleImportStepsFromTask(e.target.value)}
                  className="w-full rounded-lg border border-white/10 bg-[#0b0f0d] px-2.5 py-1.5 text-[11px] text-white outline-none focus:border-emerald-500/50"
                >
                  <option value="">Import steps from a completed task…</option>
                  {completedTasksWithPlans.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.id} · {t.prompt.slice(0, 50)} ({t.plan?.ordered_steps.length} steps)
                    </option>
                  ))}
                </select>
              )}

              {draftSteps.length > 0 ? (
                <div className="space-y-1 rounded-lg bg-black/40 p-2 font-mono text-[10px] text-zinc-300">
                  {draftSteps.map((s, idx) => (
                    <div key={s.id} className="truncate">
                      {idx + 1}. {s.actionType} → {s.target || s.title}
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-[11px] text-amber-300/90">
                  No executable steps attached. Import a completed task&apos;s plan above, use
                  Save as Workflow from Task Centre, or switch to AI Plan mode.
                </p>
              )}
            </div>
          )}

          <label className="block">
            <span className="text-xs font-medium text-zinc-300">Description</span>
            <input
              type="text"
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Short summary of what this playbook automates"
              className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
            />
          </label>

          <label className="block">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-zinc-300">Prompt Instruction</span>
              <button
                type="button"
                onClick={syncParametersFromPrompt}
                className="inline-flex items-center gap-1 text-[11px] font-medium text-emerald-300 hover:text-emerald-200"
              >
                <Zap className="h-3 w-3" />
                Detect {`{{params}}`}
              </button>
            </div>
            <textarea
              rows={3}
              required
              value={promptTemplate}
              onChange={(e) => setPromptTemplate(e.target.value)}
              placeholder="Use {{param}} placeholders for runtime inputs, e.g. Open {{site}} and search for {{query}}."
              className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
            />
          </label>

          {/* Runtime Parameters Editor */}
          <div className="space-y-2 rounded-xl border border-white/[0.08] bg-black/25 p-3">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-zinc-300">
                Runtime Parameters ({parameters.length})
              </span>
              <button
                type="button"
                onClick={() =>
                  setParameters((prev) => [
                    ...prev,
                    { name: '', label: '', defaultValue: '', required: true },
                  ])
                }
                className="text-[11px] font-medium text-emerald-300 hover:text-emerald-200"
              >
                + Add Parameter
              </button>
            </div>

            {parameters.map((param, idx) => (
              <div key={idx} className="grid grid-cols-12 items-center gap-2">
                <input
                  type="text"
                  placeholder="name"
                  value={param.name}
                  onChange={(e) =>
                    setParameters((prev) =>
                      prev.map((p, i) =>
                        i === idx
                          ? { ...p, name: e.target.value, label: p.label || e.target.value }
                          : p
                      )
                    )
                  }
                  className="col-span-4 rounded-lg border border-white/10 bg-black/40 px-2 py-1.5 font-mono text-[11px] text-white outline-none focus:border-emerald-500/50"
                />
                <input
                  type="text"
                  placeholder="default value"
                  value={param.defaultValue ?? ''}
                  onChange={(e) =>
                    setParameters((prev) =>
                      prev.map((p, i) => (i === idx ? { ...p, defaultValue: e.target.value } : p))
                    )
                  }
                  className="col-span-4 rounded-lg border border-white/10 bg-black/40 px-2 py-1.5 text-[11px] text-white outline-none focus:border-emerald-500/50"
                />
                <label className="col-span-3 flex items-center gap-1.5 text-[11px] text-zinc-300">
                  <input
                    type="checkbox"
                    checked={Boolean(param.required)}
                    onChange={(e) =>
                      setParameters((prev) =>
                        prev.map((p, i) =>
                          i === idx ? { ...p, required: e.target.checked } : p
                        )
                      )
                    }
                    className="accent-emerald-500"
                  />
                  Required
                </label>
                <button
                  type="button"
                  onClick={() => setParameters((prev) => prev.filter((_, i) => i !== idx))}
                  aria-label="Remove parameter"
                  className="col-span-1 text-zinc-500 hover:text-rose-300"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </div>
            ))}
          </div>

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              disabled={saving}
              onClick={() => setFormOpen(false)}
              className="rounded-xl border border-white/10 px-4 py-2 text-xs font-medium text-zinc-300 hover:bg-white/[0.05]"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={saving}
              className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-60"
            >
              {saving && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
              {editingWorkflow ? 'Update Workflow' : 'Save Workflow'}
            </button>
          </div>
        </form>
      </Modal>

      {/* Run Parameterized Workflow Modal */}
      <Modal
        open={Boolean(workflowToRun)}
        onClose={() => !busyWorkflowIds[workflowToRun?.id ?? ''] && setWorkflowToRun(null)}
        title={`Run ${workflowToRun?.name ?? 'Workflow'}`}
        subtitle="Provide runtime parameter values before dispatching to TaskOrchestrator."
      >
        {workflowToRun && (
          <form onSubmit={(e) => void handleConfirmRunWithParams(e)} className="space-y-4">
            {runParamError && (
              <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                {runParamError}
              </div>
            )}

            {resolveWorkflowParams(workflowToRun).map((param) => (
              <label key={param.name} className="block">
                <span className="text-xs font-medium text-zinc-300">
                  {param.label || param.name}
                  {param.required && <span className="ml-1 text-emerald-400">*</span>}
                </span>
                <input
                  type="text"
                  required={Boolean(param.required)}
                  value={runParamValues[param.name] ?? ''}
                  onChange={(e) =>
                    setRunParamValues((prev) => ({ ...prev, [param.name]: e.target.value }))
                  }
                  placeholder={`Enter ${param.label || param.name}`}
                  className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
                />
              </label>
            ))}

            <div className="flex justify-end gap-2 pt-2">
              <button
                type="button"
                onClick={() => setWorkflowToRun(null)}
                className="rounded-xl border border-white/10 px-4 py-2 text-xs font-medium text-zinc-300 hover:bg-white/[0.05]"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={Boolean(busyWorkflowIds[workflowToRun.id])}
                className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-60"
              >
                {busyWorkflowIds[workflowToRun.id] ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <Play className="h-3.5 w-3.5 fill-current" />
                )}
                Execute Workflow
              </button>
            </div>
          </form>
        )}
      </Modal>

      {/* Delete Confirmation Modal */}
      <Modal
        open={Boolean(workflowToDelete)}
        onClose={() => setWorkflowToDelete(null)}
        title="Delete Workflow"
        subtitle="This removes the saved workflow playbook from the backend database. Existing task history is preserved."
      >
        {workflowToDelete && (
          <div className="space-y-4">
            <p className="text-xs text-zinc-300">
              Are you sure you want to delete{' '}
              <span className="font-semibold text-white">{workflowToDelete.name}</span>?
            </p>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setWorkflowToDelete(null)}
                className="rounded-xl border border-white/10 px-4 py-2 text-xs font-medium text-zinc-300 hover:bg-white/[0.05]"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={() => void handleConfirmDelete()}
                disabled={Boolean(busyWorkflowIds[workflowToDelete.id])}
                className="inline-flex items-center gap-1.5 rounded-xl bg-rose-500 px-4 py-2 text-xs font-semibold text-white hover:bg-rose-400 disabled:opacity-60"
              >
                {busyWorkflowIds[workflowToDelete.id] && (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                )}
                Confirm Delete
              </button>
            </div>
          </div>
        )}
      </Modal>
      <WorkflowRunHistoryModal
        workflow={workflowForHistory}
        onClose={() => setWorkflowForHistory(null)}
      />
    </div>
  );
};
