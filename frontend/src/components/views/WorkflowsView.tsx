import React, { useMemo, useState } from 'react';
import { Calendar, Clock, GitBranch, Play, Plus } from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import type { WorkflowTemplate } from '../../types/zoperator';
import { GlassCard } from '../ui/GlassCard';
import { Modal } from '../ui/Modal';
import { StatusBadge } from '../ui/StatusBadge';

const CATEGORIES: Array<'All' | WorkflowTemplate['category']> = [
  'All',
  'Data Extraction',
  'QA & Monitoring',
  'Operations',
  'Research',
];

export const WorkflowsView: React.FC = () => {
  const { workflows, addWorkflow, setCommandDraft, setActiveSection } = useOperator();
  const [category, setCategory] = useState<'All' | WorkflowTemplate['category']>('All');
  const [createOpen, setCreateOpen] = useState(false);

  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [wfCategory, setWfCategory] = useState<WorkflowTemplate['category']>('Operations');
  const [promptTemplate, setPromptTemplate] = useState('');
  const [schedule, setSchedule] = useState('On-Demand');

  const filtered = useMemo(
    () => workflows.filter((w) => category === 'All' || w.category === category),
    [category, workflows]
  );

  const handleLoadInDashboard = (wf: WorkflowTemplate) => {
    setCommandDraft(wf.promptTemplate);
    setActiveSection('dashboard');
  };

  const handleCreate = (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim() || !promptTemplate.trim()) return;
    addWorkflow({
      name: name.trim(),
      description: description.trim() || 'Custom operator workflow.',
      category: wfCategory,
      schedule: schedule.trim() || 'On-Demand',
      estimatedDuration: '~45s',
      promptTemplate: promptTemplate.trim(),
      steps: [
        {
          id: 's1',
          title: 'Initialize Context',
          actionType: 'navigate',
          instruction: 'Open target URL in isolated browser context.',
        },
        {
          id: 's2',
          title: 'Execute & Verify',
          actionType: 'verify',
          instruction: promptTemplate.trim(),
        },
      ],
      isPreview: false,
    });
    setName('');
    setDescription('');
    setPromptTemplate('');
    setCreateOpen(false);
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="font-display text-2xl font-bold text-white">Workflows</h1>
          <p className="mt-1 text-sm text-zinc-400">
            Reusable multi-step browser automation playbooks ready for one-click dispatch.
          </p>
        </div>

        <button
          type="button"
          onClick={() => setCreateOpen(true)}
          className="inline-flex items-center gap-2 self-start rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 transition-colors hover:bg-emerald-400"
        >
          <Plus className="h-3.5 w-3.5" />
          Create Workflow
        </button>
      </div>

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

      {/* Workflow Cards */}
      <div className="grid gap-5 md:grid-cols-2 xl:grid-cols-3">
        {filtered.map((wf) => (
          <GlassCard key={wf.id} className="flex flex-col justify-between p-5">
            <div>
              <div className="flex items-start justify-between gap-2">
                <div className="flex items-center gap-2">
                  <div className="flex h-8 w-8 items-center justify-center rounded-lg border border-emerald-500/25 bg-emerald-500/10 text-emerald-300">
                    <GitBranch className="h-4 w-4" />
                  </div>
                  <span className="text-[11px] font-medium text-emerald-300">{wf.category}</span>
                </div>
                {wf.isPreview && <StatusBadge label="UI Preview Template" tone="amber" />}
              </div>

              <h3 className="mt-3.5 font-display text-base font-semibold text-white">
                {wf.name}
              </h3>
              <p className="mt-1.5 text-xs leading-relaxed text-zinc-400">{wf.description}</p>

              {/* Step Pipeline Preview */}
              <div className="mt-4 space-y-1.5 rounded-xl border border-white/[0.06] bg-black/30 p-3">
                {wf.steps.map((step, i) => (
                  <div key={step.id} className="flex items-center gap-2 text-[11px]">
                    <span className="font-mono text-emerald-400">{i + 1}.</span>
                    <span className="text-zinc-200 truncate">{step.title}</span>
                  </div>
                ))}
              </div>
            </div>

            <div className="mt-5 flex items-center justify-between border-t border-white/[0.06] pt-3.5">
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

              <button
                type="button"
                onClick={() => handleLoadInDashboard(wf)}
                className="inline-flex items-center gap-1.5 rounded-xl border border-emerald-500/30 bg-emerald-500/12 px-3 py-1.5 text-xs font-medium text-emerald-200 transition-colors hover:bg-emerald-500/22"
              >
                <Play className="h-3 w-3 fill-current" />
                Load
              </button>
            </div>
          </GlassCard>
        ))}
      </div>

      {/* Create Workflow Modal */}
      <Modal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        title="Create Workflow Playbook"
        subtitle="Save a reusable natural-language automation prompt."
      >
        <form onSubmit={handleCreate} className="space-y-4">
          <label className="block">
            <span className="text-xs font-medium text-zinc-300">Workflow Name</span>
            <input
              type="text"
              required
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g., Daily Dashboard Health Audit"
              className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
            />
          </label>

          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block">
              <span className="text-xs font-medium text-zinc-300">Category</span>
              <select
                value={wfCategory}
                onChange={(e) => setWfCategory(e.target.value as WorkflowTemplate['category'])}
                className="mt-1.5 w-full rounded-xl border border-white/10 bg-[#0b0f0d] px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
              >
                <option value="Operations">Operations</option>
                <option value="Data Extraction">Data Extraction</option>
                <option value="QA & Monitoring">QA & Monitoring</option>
                <option value="Research">Research</option>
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
          </div>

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
            <span className="text-xs font-medium text-zinc-300">Prompt Instruction</span>
            <textarea
              rows={3}
              required
              value={promptTemplate}
              onChange={(e) => setPromptTemplate(e.target.value)}
              placeholder="Describe the exact browser actions and verification checks…"
              className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
            />
          </label>

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={() => setCreateOpen(false)}
              className="rounded-xl border border-white/10 px-4 py-2 text-xs font-medium text-zinc-300 hover:bg-white/[0.05]"
            >
              Cancel
            </button>
            <button
              type="submit"
              className="rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-emerald-400"
            >
              Save Workflow
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
};
