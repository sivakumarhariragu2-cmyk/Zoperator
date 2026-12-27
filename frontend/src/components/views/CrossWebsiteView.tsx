import React, { useCallback, useEffect, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  ArrowUpRight,
  Copy,
  ExternalLink,
  Layers,
  Loader2,
  Play,
  Plus,
  ShieldCheck,
  Trash2,
} from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import { ApiError, apiClient } from '../../services/api';
import type { CrossWebsiteCompareResponse } from '../../types/zoperator';
import { EmptyState } from '../ui/EmptyState';
import { GlassCard } from '../ui/GlassCard';
import { StatusBadge } from '../ui/StatusBadge';

export const CrossWebsiteView: React.FC = () => {
  const {
    systemHealth,
    settings,
    executionMode,
    refreshData,
    setActiveTaskId,
    setActiveSection,
    pushToast,
  } = useOperator();

  const [objective, setObjective] = useState('');
  const [urls, setUrls] = useState<string[]>(['', '']);
  const [fieldsInput, setFieldsInput] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [history, setHistory] = useState<CrossWebsiteCompareResponse[]>([]);
  const [activeReport, setActiveReport] = useState<CrossWebsiteCompareResponse | null>(null);

  const isBackendConnected = systemHealth.status === 'connected';

  const loadHistory = useCallback(async () => {
    if (!isBackendConnected) return;
    setLoadingHistory(true);
    try {
      const items = await apiClient.listCrossWebsiteTasks();
      setHistory(items);
      setActiveReport((prev) => prev ?? items[0] ?? null);
    } catch {
      // Keep current state when offline or unavailable
    } finally {
      setLoadingHistory(false);
    }
  }, [isBackendConnected]);

  useEffect(() => {
    void loadHistory();
  }, [loadHistory]);

  const handleAddUrl = () => {
    if (urls.length >= 10) return;
    setUrls((prev) => [...prev, '']);
  };

  const handleRemoveUrl = (idx: number) => {
    if (urls.length <= 2) return;
    setUrls((prev) => prev.filter((_, i) => i !== idx));
  };

  const handleUrlChange = (idx: number, val: string) => {
    setUrls((prev) => prev.map((u, i) => (i === idx ? val : u)));
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanObjective = objective.trim();
    const cleanUrls = urls.map((u) => u.trim()).filter(Boolean);
    if (cleanObjective.length < 3) {
      setError('Enter a clear comparison objective.');
      return;
    }
    if (cleanUrls.length < 2) {
      setError('Provide at least 2 website URLs to compare.');
      return;
    }
    if (!isBackendConnected) {
      setError('Backend is offline. Connect FastAPI to run Cross-Website Intelligence.');
      return;
    }

    setSubmitting(true);
    setError(null);
    const parsedFields = fieldsInput
      .split(',')
      .map((f) => f.trim())
      .filter(Boolean);

    try {
      const res = await apiClient.compareCrossWebsite({
        objective: cleanObjective,
        urls: cleanUrls,
        fields: parsedFields,
        mode: executionMode,
        headless: settings.headlessBrowser,
        strictVerification: settings.strictVerification,
      });
      setActiveReport(res);
      setHistory((prev) => [res, ...prev.filter((item) => item.taskId !== res.taskId)]);
      await refreshData();
      pushToast({
        title:
          res.report.outcome === 'success'
            ? 'Cross-Website Comparison Completed'
            : res.report.outcome === 'partial_success'
            ? 'Comparison Completed (Partial Success)'
            : 'Comparison Failed',
        description: `Task ${res.taskId}`,
        tone:
          res.report.outcome === 'success'
            ? 'emerald'
            : res.report.outcome === 'partial_success'
            ? 'amber'
            : 'rose',
      });
    } catch (err) {
      const msg =
        err instanceof ApiError
          ? err.detail || err.message
          : err instanceof Error
          ? err.message
          : 'Cross-Website comparison failed.';
      setError(msg);
      pushToast({
        title: 'Cross-Website Comparison Error',
        description: msg,
        tone: 'rose',
      });
    } finally {
      setSubmitting(false);
    }
  };

  const report = activeReport?.report ?? null;

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="font-display text-2xl font-bold text-white">
            Cross-Website Intelligence
          </h1>
          <p className="mt-1 text-sm text-zinc-400">
            Extract, normalize, verify, and compare structured records across multiple websites in one run.
          </p>
        </div>

        {history.length > 0 && (
          <select
            aria-label="Select comparison report"
            value={activeReport?.taskId ?? ''}
            onChange={(e) => {
              const found = history.find((h) => h.taskId === e.target.value) ?? null;
              setActiveReport(found);
            }}
            className="rounded-xl border border-white/10 bg-[#0b0f0d] px-3 py-2 font-mono text-xs text-white outline-none focus:border-emerald-500/50"
          >
            {history.map((item) => (
              <option key={item.taskId} value={item.taskId}>
                {item.taskId} · {item.report.outcome.toUpperCase()}
              </option>
            ))}
          </select>
        )}
      </div>

      {/* Input Form */}
      <GlassCard className="p-5">
        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
          {error && (
            <div className="flex items-center gap-2 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3.5 py-2.5 text-xs text-rose-200">
              <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
              <span>{error}</span>
            </div>
          )}

          <label className="block">
            <span className="text-xs font-medium text-zinc-300">Comparison Objective</span>
            <textarea
              rows={2}
              value={objective}
              onChange={(e) => setObjective(e.target.value)}
              placeholder="e.g., Compare Samsung Galaxy S25 Ultra 256GB prices across Flipkart and Amazon India. Extract price, MRP, rating, review count and product URL."
              className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
            />
          </label>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-zinc-300">
                Target Websites ({urls.length})
              </span>
              <button
                type="button"
                onClick={handleAddUrl}
                disabled={urls.length >= 10}
                className="inline-flex items-center gap-1 text-[11px] font-medium text-emerald-300 hover:text-emerald-200 disabled:opacity-40"
              >
                <Plus className="h-3 w-3" />
                Add Website
              </button>
            </div>

            <div className="grid gap-2 sm:grid-cols-2">
              {urls.map((u, idx) => (
                <div key={idx} className="flex items-center gap-2">
                  <input
                    type="text"
                    aria-label={`Website URL ${idx + 1}`}
                    value={u}
                    onChange={(e) => handleUrlChange(idx, e.target.value)}
                    placeholder={`https://website-${idx + 1}.com/...`}
                    className="w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
                  />
                  {urls.length > 2 && (
                    <button
                      type="button"
                      onClick={() => handleRemoveUrl(idx)}
                      aria-label={`Remove Website ${idx + 1}`}
                      className="rounded-lg p-2 text-zinc-400 hover:bg-rose-500/15 hover:text-rose-300"
                    >
                      <Trash2 className="h-3.5 w-3.5" />
                    </button>
                  )}
                </div>
              ))}
            </div>
          </div>

          <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
            <label className="block flex-1">
              <span className="text-xs font-medium text-zinc-300">
                Target Fields (optional, comma-separated)
              </span>
              <input
                type="text"
                value={fieldsInput}
                onChange={(e) => setFieldsInput(e.target.value)}
                placeholder="price, ram, storage, rating, url"
                className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
              />
            </label>

            <button
              type="submit"
              disabled={submitting || !isBackendConnected}
              className="inline-flex items-center justify-center gap-2 rounded-xl bg-emerald-500 px-4 py-2.5 text-xs font-semibold text-zinc-950 transition-colors hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-50"
            >
              {submitting ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Play className="h-3.5 w-3.5 fill-current" />
              )}
              {submitting ? 'Comparing Websites…' : 'Run Comparison'}
            </button>
          </div>
        </form>
      </GlassCard>

      {/* Report Display */}
      {loadingHistory && !report ? (
        <GlassCard className="p-8">
          <div className="flex items-center justify-center gap-2 text-xs text-zinc-400">
            <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
            Loading comparison reports…
          </div>
        </GlassCard>
      ) : !report ? (
        <GlassCard>
          <EmptyState
            icon={Layers}
            title="No cross-website comparison yet"
            description="Enter an objective and at least two website URLs above to extract, normalize, and compare data."
          />
        </GlassCard>
      ) : (
        <div className="space-y-6">
          {/* Summary Header */}
          <GlassCard className="p-5">
            <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
              <div className="space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-xs text-zinc-400">{report.taskId}</span>
                  <StatusBadge
                    label={report.outcome.replace('_', ' ').toUpperCase()}
                    tone={
                      report.outcome === 'success'
                        ? 'emerald'
                        : report.outcome === 'partial_success'
                        ? 'amber'
                        : 'rose'
                    }
                  />
                </div>
                <p className="text-sm font-medium text-white">{report.objective}</p>
              </div>

              <button
                type="button"
                onClick={() => {
                  setActiveTaskId(report.taskId);
                  setActiveSection('execution-verification');
                }}
                className="inline-flex shrink-0 items-center gap-1.5 rounded-xl border border-emerald-500/30 bg-emerald-500/12 px-3.5 py-2 text-xs font-semibold text-emerald-200 hover:bg-emerald-500/20"
              >
                View Trace & Logs
                <ArrowUpRight className="h-3.5 w-3.5" />
              </button>
            </div>
          </GlassCard>

          {/* Individual Website Execution Status */}
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {report.siteResults.map((site) => (
              <GlassCard key={site.websiteUrl} className="p-4 space-y-2">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-display text-sm font-semibold text-white">
                    {site.websiteLabel}
                  </span>
                  <StatusBadge
                    label={
                      site.status === 'not_found'
                        ? 'NOT FOUND'
                        : site.status === 'blocked'
                        ? 'BLOCKED'
                        : site.status.replace('_', ' ').toUpperCase()
                    }
                    tone={
                      site.status === 'completed'
                        ? 'emerald'
                        : site.status === 'not_found' || site.status === 'awaiting_approval'
                        ? 'amber'
                        : 'rose'
                    }
                  />
                </div>
                <a
                  href={site.websiteUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 truncate font-mono text-[11px] text-emerald-300 hover:underline"
                >
                  {site.websiteUrl}
                  <ExternalLink className="h-3 w-3 shrink-0" />
                </a>
                <p className="text-xs text-zinc-400">
                  {site.errorMessage ? (
                    <span className="text-rose-300">{site.errorMessage}</span>
                  ) : (
                    `${site.records.length} record(s) extracted`
                  )}
                </p>
              </GlassCard>
            ))}
          </div>

          {/* Lowest Price Summary */}
          {report.lowestPrice && (
            <GlassCard className="p-4 flex flex-wrap items-center justify-between gap-2">
              <div>
                <p className="text-xs font-semibold uppercase tracking-wider text-zinc-400">
                  {report.lowestPrice.isConfirmedCheapestOverall
                    ? 'Lowest Confirmed Price'
                    : 'Lowest Observed Price'}
                </p>
                <p className="mt-1 text-sm font-medium text-emerald-200">
                  {report.lowestPrice.label}
                </p>
              </div>
              <StatusBadge
                label={report.lowestPrice.price}
                tone={report.lowestPrice.isConfirmedCheapestOverall ? 'emerald' : 'amber'}
              />
            </GlassCard>
          )}

          {/* Normalized Comparison Table */}
          <GlassCard className="overflow-hidden">
            <div className="border-b border-white/[0.06] px-5 py-3.5">
              <h2 className="font-display text-sm font-semibold text-white">
                Normalized Comparison Matrix
              </h2>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-white/[0.06] bg-white/[0.02] text-[11px] uppercase tracking-wider text-zinc-400">
                  <tr>
                    <th className="px-4 py-3 font-semibold">Field</th>
                    {report.siteResults.map((s) => (
                      <th key={s.websiteUrl} className="px-4 py-3 font-semibold">
                        {s.websiteLabel}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/[0.05]">
                  {report.comparisonRows.map((row) => (
                    <tr key={row.field} className="hover:bg-white/[0.02]">
                      <td className="px-4 py-3 font-medium text-zinc-200">
                        <div className="flex items-center gap-2">
                          <span className="capitalize">{row.field}</span>
                          {row.hasConflict && <StatusBadge label="Conflict" tone="amber" />}
                        </div>
                      </td>
                      {report.siteResults.map((s) => {
                        const val = row.values[s.websiteLabel];
                        const orig = row.originals[s.websiteLabel];
                        const displayVal =
                          val !== null && val !== undefined && String(val).trim()
                            ? String(val)
                            : null;
                        const origStr =
                          orig !== null && orig !== undefined && String(orig).trim()
                            ? String(orig)
                            : null;
                        return (
                          <td key={s.websiteUrl} className="px-4 py-3 text-zinc-100">
                            {displayVal ? (
                              row.field === 'url' ? (
                                <a
                                  href={displayVal}
                                  target="_blank"
                                  rel="noreferrer"
                                  className="inline-flex items-center gap-1 font-mono text-[11px] text-emerald-300 hover:underline"
                                >
                                  Source Link
                                  <ExternalLink className="h-3 w-3" />
                                </a>
                              ) : (
                                <div>
                                  <div>{displayVal}</div>
                                  {origStr && origStr !== displayVal && (
                                    <div className="mt-0.5 text-[10px] text-zinc-500">
                                      Raw: {origStr}
                                    </div>
                                  )}
                                </div>
                              )
                            ) : (
                              <span className="text-zinc-500">—</span>
                            )}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </GlassCard>

          {/* Conflicts, Missing Values, Duplicates */}
          <div className="grid gap-5 lg:grid-cols-3">
            <GlassCard className="p-4 space-y-2.5">
              <div className="flex items-center gap-2 text-xs font-semibold text-amber-200">
                <AlertTriangle className="h-4 w-4 text-amber-300" />
                Conflicting Values ({report.conflictingValues.length})
              </div>
              {report.conflictingValues.length === 0 ? (
                <p className="text-xs text-zinc-500">No conflicting values detected.</p>
              ) : (
                <ul className="space-y-1.5 text-xs text-zinc-300">
                  {report.conflictingValues.map((c) => (
                    <li key={c.field} className="rounded-lg bg-black/30 p-2">
                      <span className="font-semibold capitalize text-white">{c.field}:</span>{' '}
                      {Object.entries(c.valuesBySite)
                        .map(([site, v]) => `${site}: ${v}`)
                        .join(' vs ')}
                    </li>
                  ))}
                </ul>
              )}
            </GlassCard>

            <GlassCard className="p-4 space-y-2.5">
              <div className="flex items-center gap-2 text-xs font-semibold text-zinc-200">
                <AlertCircle className="h-4 w-4 text-zinc-400" />
                Missing Values ({report.missingValues.length})
              </div>
              {report.missingValues.length === 0 ? (
                <p className="text-xs text-zinc-500">All requested fields present.</p>
              ) : (
                <ul className="space-y-1.5 text-xs text-zinc-300">
                  {report.missingValues.map((m, i) => (
                    <li key={`${m.websiteLabel}-${m.field}-${i}`} className="rounded-lg bg-black/30 p-2">
                      <span className="font-medium text-white">{m.websiteLabel}</span>: missing{' '}
                      <span className="font-mono text-amber-300">{m.field}</span>
                    </li>
                  ))}
                </ul>
              )}
            </GlassCard>

            <GlassCard className="p-4 space-y-2.5">
              <div className="flex items-center gap-2 text-xs font-semibold text-zinc-200">
                <Copy className="h-4 w-4 text-emerald-400" />
                Duplicate Records ({report.duplicates.length})
              </div>
              {report.duplicates.length === 0 ? (
                <p className="text-xs text-zinc-500">No duplicate records detected.</p>
              ) : (
                <ul className="space-y-1.5 text-xs text-zinc-300">
                  {report.duplicates.map((d, i) => (
                    <li key={`${d.websiteLabel}-${i}`} className="rounded-lg bg-black/30 p-2">
                      <span className="font-medium text-white">{d.title}</span> on {d.websiteLabel}{' '}
                      (matches {d.duplicateOfSite})
                    </li>
                  ))}
                </ul>
              )}
            </GlassCard>
          </div>

          {/* Verification Evidence */}
          {activeReport && activeReport.verifications.length > 0 && (
            <GlassCard className="p-5 space-y-3">
              <div className="flex items-center gap-2 text-sm font-semibold text-white">
                <ShieldCheck className="h-4 w-4 text-emerald-400" />
                Verification & Evidence
              </div>
              <div className="grid gap-3 sm:grid-cols-2">
                {activeReport.verifications.map((ver) => (
                  <div
                    key={ver.id}
                    className="rounded-xl border border-white/[0.06] bg-black/30 p-3 space-y-1.5"
                  >
                    <div className="flex items-start justify-between gap-2">
                      <p className="text-xs font-semibold text-white">{ver.label}</p>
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
                    <p className="text-[11px] text-zinc-400">{ver.detail}</p>
                  </div>
                ))}
              </div>
            </GlassCard>
          )}
        </div>
      )}
    </div>
  );
};
