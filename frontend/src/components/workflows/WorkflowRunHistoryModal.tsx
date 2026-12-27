import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertCircle,
  ArrowUpRight,
  ChevronLeft,
  ChevronRight,
  History,
  Loader2,
  RefreshCw,
} from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import { ApiError, apiClient } from '../../services/api';
import type { WorkflowRunHistoryResponse, WorkflowTemplate } from '../../types/zoperator';
import { EmptyState } from '../ui/EmptyState';
import { Modal } from '../ui/Modal';
import { StatusBadge } from '../ui/StatusBadge';

interface WorkflowRunHistoryModalProps {
  workflow: WorkflowTemplate | null;
  onClose: () => void;
}

const PAGE_SIZE = 5;

function formatDuration(ms?: number | null): string {
  if (ms === null || ms === undefined) return '—';
  if (ms < 1000) return `${ms}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

function formatDateTime(iso?: string | null): string {
  if (!iso) return '—';
  return new Date(iso).toLocaleString();
}

export const WorkflowRunHistoryModal: React.FC<WorkflowRunHistoryModalProps> = ({
  workflow,
  onClose,
}) => {
  const { setActiveTaskId, setActiveSection } = useOperator();
  const [offset, setOffset] = useState(0);
  const [data, setData] = useState<WorkflowRunHistoryResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadRuns = useCallback(
    async (wfId: string, pageOffset: number) => {
      setLoading(true);
      setError(null);
      try {
        const res = await apiClient.getWorkflowRuns(wfId, PAGE_SIZE, pageOffset);
        setData(res);
      } catch (err) {
        const msg =
          err instanceof ApiError
            ? err.detail || err.message
            : err instanceof Error
            ? err.message
            : 'Unable to load workflow run history.';
        setError(msg);
      } finally {
        setLoading(false);
      }
    },
    []
  );

  useEffect(() => {
    if (!workflow) {
      setData(null);
      setError(null);
      setOffset(0);
      return;
    }
    setOffset(0);
    void loadRuns(workflow.id, 0);
  }, [loadRuns, workflow]);

  const handlePageChange = (nextOffset: number) => {
    if (!workflow) return;
    setOffset(nextOffset);
    void loadRuns(workflow.id, nextOffset);
  };

  const openRunInSection = (taskId: string, section: 'task-centre' | 'reports-history') => {
    setActiveTaskId(taskId);
    setActiveSection(section);
    onClose();
  };

  return (
    <Modal
      open={Boolean(workflow)}
      onClose={onClose}
      title={workflow ? `Run History — ${workflow.name}` : 'Workflow Run History'}
      subtitle="Aggregated analytics and individual task executions linked to this workflow."
      maxWidthClass="max-w-3xl"
    >
      {workflow && (
        <div className="space-y-4">
          {loading && !data ? (
            <div className="flex items-center justify-center gap-2 py-10 text-xs text-zinc-400">
              <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
              Loading workflow run history…
            </div>
          ) : error ? (
            <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 p-4 text-xs text-rose-200 space-y-3">
              <div className="flex items-center gap-2 font-medium">
                <AlertCircle className="h-4 w-4 text-rose-400" />
                {error}
              </div>
              <button
                type="button"
                onClick={() => void loadRuns(workflow.id, offset)}
                className="inline-flex items-center gap-1.5 rounded-lg border border-rose-400/30 bg-rose-500/15 px-3 py-1.5 text-xs font-medium text-rose-100 hover:bg-rose-500/25"
              >
                <RefreshCw className="h-3 w-3" />
                Retry
              </button>
            </div>
          ) : data ? (
            <>
              {/* Workflow-level Statistics */}
              <div className="grid grid-cols-2 gap-3 sm:grid-cols-5">
                <div className="rounded-xl border border-white/[0.07] bg-black/30 p-3">
                  <div className="text-[11px] text-zinc-400">Total Runs</div>
                  <div className="mt-1 font-display text-lg font-bold text-white">
                    {data.stats.totalRuns}
                  </div>
                </div>
                <div className="rounded-xl border border-white/[0.07] bg-black/30 p-3">
                  <div className="text-[11px] text-zinc-400">Successful</div>
                  <div className="mt-1 font-display text-lg font-bold text-emerald-300">
                    {data.stats.successfulRuns}
                  </div>
                </div>
                <div className="rounded-xl border border-white/[0.07] bg-black/30 p-3">
                  <div className="text-[11px] text-zinc-400">Failed</div>
                  <div className="mt-1 font-display text-lg font-bold text-rose-300">
                    {data.stats.failedRuns}
                  </div>
                </div>
                <div className="rounded-xl border border-white/[0.07] bg-black/30 p-3">
                  <div className="text-[11px] text-zinc-400">Success Rate</div>
                  <div className="mt-1 font-display text-lg font-bold text-white">
                    {data.stats.successRate !== null && data.stats.successRate !== undefined
                      ? `${data.stats.successRate}%`
                      : '—'}
                  </div>
                </div>
                <div className="col-span-2 rounded-xl border border-white/[0.07] bg-black/30 p-3 sm:col-span-1">
                  <div className="text-[11px] text-zinc-400">Last Executed</div>
                  <div className="mt-1 text-[11px] font-mono text-zinc-200">
                    {formatDateTime(data.stats.lastRunAt)}
                  </div>
                </div>
              </div>

              {/* Runs List or Empty State */}
              {data.runs.length === 0 ? (
                <EmptyState
                  icon={History}
                  title="No executions recorded yet"
                  description="Run this workflow using Run Now to record task executions and analytics."
                />
              ) : (
                <div className="space-y-2.5">
                  {data.runs.map((run) => (
                    <div
                      key={run.taskId}
                      className="rounded-xl border border-white/[0.07] bg-black/30 p-3.5 space-y-2"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-mono text-xs text-zinc-200">{run.taskId}</span>
                          <StatusBadge
                            label={run.status.toUpperCase()}
                            tone={
                              run.status === 'completed'
                                ? 'emerald'
                                : run.status === 'failed'
                                ? 'rose'
                                : 'amber'
                            }
                          />
                          <span className="font-mono text-[11px] text-zinc-400">
                            Duration: {formatDuration(run.durationMs)}
                          </span>
                        </div>

                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() => openRunInSection(run.taskId, 'task-centre')}
                            className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-[11px] font-medium text-emerald-300 hover:bg-emerald-500/20"
                          >
                            Task Centre
                            <ArrowUpRight className="h-3 w-3" />
                          </button>
                          <button
                            type="button"
                            onClick={() => openRunInSection(run.taskId, 'reports-history')}
                            className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-1 text-[11px] font-medium text-zinc-300 hover:bg-white/[0.08]"
                          >
                            Reports
                            <ArrowUpRight className="h-3 w-3" />
                          </button>
                        </div>
                      </div>

                      <div className="grid gap-2 text-[11px] text-zinc-400 sm:grid-cols-2">
                        <div>
                          Started:{' '}
                          <span className="font-mono text-zinc-300">
                            {formatDateTime(run.startedAt ?? run.createdAt)}
                          </span>
                        </div>
                        <div>
                          Completed:{' '}
                          <span className="font-mono text-zinc-300">
                            {formatDateTime(run.completedAt)}
                          </span>
                        </div>
                      </div>

                      {run.errorMessage && (
                        <div className="rounded-lg border border-rose-500/25 bg-rose-500/10 px-2.5 py-1.5 text-[11px] text-rose-200">
                          {run.errorMessage}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}

              {/* Pagination */}
              {data.total > 0 && (
                <div className="flex items-center justify-between border-t border-white/[0.07] pt-3 text-xs text-zinc-400">
                  <span>
                    Showing {data.offset + 1}–{data.offset + data.runs.length} of {data.total}
                  </span>
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={loading || data.offset === 0}
                      onClick={() => handlePageChange(Math.max(0, data.offset - PAGE_SIZE))}
                      className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-1 text-xs text-zinc-300 hover:bg-white/[0.08] disabled:opacity-40"
                    >
                      <ChevronLeft className="h-3.5 w-3.5" />
                      Previous
                    </button>
                    <button
                      type="button"
                      disabled={loading || !data.hasMore}
                      onClick={() => handlePageChange(data.offset + PAGE_SIZE)}
                      className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-1 text-xs text-zinc-300 hover:bg-white/[0.08] disabled:opacity-40"
                    >
                      Next
                      <ChevronRight className="h-3.5 w-3.5" />
                    </button>
                  </div>
                </div>
              )}
            </>
          ) : null}
        </div>
      )}
    </Modal>
  );
};
