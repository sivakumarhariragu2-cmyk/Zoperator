import React, { useEffect, useMemo, useState } from 'react';
import {
  ArrowRight,
  Camera,
  Clock,
  Eye,
  Globe,
  History,
  Layers,
  Monitor,
  Play,
  Plus,
  Power,
  RefreshCw,
  RotateCw,
  Shield,
} from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import { apiClient } from '../../services/api';
import type {
  BrowserEngineInfo,
  BrowserSessionScreenshot,
  CrossBrowserCheckResponse,
} from '../../types/zoperator';
import { EmptyState } from '../ui/EmptyState';
import { GlassCard } from '../ui/GlassCard';
import { StatusBadge } from '../ui/StatusBadge';

function formatTimestamp(iso?: string): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

export const BrowserControlView: React.FC = () => {
  const {
    sessions,
    inspectedDomBySession,
    startSession,
    inspectSession,
    navigateSession,
    refreshSession,
    screenshotSession,
    refreshSessions,
    stopSession,
    systemHealth,
    activeTask,
    settings,
  } = useOperator();

  const isBackendConnected = systemHealth.status === 'connected';

  const activeSessions = useMemo(
    () => sessions.filter((s) => !s.isPreview && s.status === 'active'),
    [sessions]
  );

  const historySessions = useMemo(
    () => sessions.filter((s) => !s.isPreview && s.status !== 'active'),
    [sessions]
  );

  const [selectedId, setSelectedId] = useState<string>('');
  const [selectedEngine, setSelectedEngine] = useState<string>('chromium');
  const [engines, setEngines] = useState<BrowserEngineInfo[]>([]);
  const [urlInput, setUrlInput] = useState<string>('');
  const [screenshot, setScreenshot] = useState<BrowserSessionScreenshot | null>(null);
  const [crossBrowserUrl, setCrossBrowserUrl] = useState<string>('https://example.com');
  const [crossBrowserEngines, setCrossBrowserEngines] = useState<string[]>([
    'chromium',
    'firefox',
    'webkit',
    'msedge',
  ]);
  const [crossBrowserReport, setCrossBrowserReport] =
    useState<CrossBrowserCheckResponse | null>(null);
  const [crossBrowserError, setCrossBrowserError] = useState<string | null>(null);
  const [crossBrowserRunning, setCrossBrowserRunning] = useState(false);
  const [inspectErrorBySession, setInspectErrorBySession] = useState<Record<string, string>>({});
  const [busyAction, setBusyAction] = useState<
    'start' | 'navigate' | 'refresh' | 'inspect' | 'screenshot' | 'stop' | 'history' | null
  >(null);

  useEffect(() => {
    if (!isBackendConnected) return;
    void apiClient
      .getBrowserEngines()
      .then((list) => setEngines(list))
      .catch(() => {
        // fallback to default chromium option
      });
  }, [isBackendConnected]);

  const selected = useMemo(
    () => activeSessions.find((s) => s.id === selectedId) ?? activeSessions[0] ?? null,
    [activeSessions, selectedId]
  );

  const inspectedDom = selected
    ? inspectedDomBySession[selected.id] ?? selected.domSummary ?? null
    : null;
  const inspectError = selected ? inspectErrorBySession[selected.id] ?? null : null;

  useEffect(() => {
    if (selected?.currentUrl) {
      setUrlInput(selected.currentUrl);
    } else if (!selected) {
      setUrlInput('');
    }
  }, [selected?.id, selected?.currentUrl]);

  const handleStartSession = async () => {
    setBusyAction('start');
    try {
      const label = `Managed ${selectedEngine.toUpperCase()} Session`;
      const created = await startSession(label, selectedEngine);
      if (created) {
        setSelectedId(created.id);
        setUrlInput(created.currentUrl || '');
        setScreenshot(null);
      }
    } finally {
      setBusyAction(null);
    }
  };

  const handleCaptureScreenshot = async () => {
    if (!selected) return;
    setBusyAction('screenshot');
    try {
      const shot = await screenshotSession(selected.id);
      if (shot) {
        setScreenshot(shot);
      }
    } finally {
      setBusyAction(null);
    }
  };

  const handleRunCrossBrowser = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!isBackendConnected || !crossBrowserUrl.trim() || crossBrowserEngines.length === 0) return;
    setCrossBrowserRunning(true);
    setCrossBrowserError(null);
    try {
      const report = await apiClient.runCrossBrowserCheck({
        url: crossBrowserUrl.trim(),
        engines: crossBrowserEngines,
        headless: settings.headlessBrowser,
      });
      setCrossBrowserReport(report);
    } catch (err) {
      setCrossBrowserError(
        err instanceof Error ? err.message : 'Cross-browser check failed.'
      );
    } finally {
      setCrossBrowserRunning(false);
    }
  };

  const handleNavigate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selected || !urlInput.trim()) return;
    setBusyAction('navigate');
    try {
      const updated = await navigateSession(selected.id, urlInput.trim());
      if (updated) {
        setUrlInput(updated.currentUrl || urlInput.trim());
      }
    } finally {
      setBusyAction(null);
    }
  };

  const handleRefreshPage = async () => {
    if (!selected) return;
    setBusyAction('refresh');
    try {
      await refreshSession(selected.id);
    } finally {
      setBusyAction(null);
    }
  };

  const handleInspectPage = async () => {
    if (!selected) return;
    const targetId = selected.id;
    setBusyAction('inspect');
    setInspectErrorBySession((prev) => {
      if (!(targetId in prev)) return prev;
      const next = { ...prev };
      delete next[targetId];
      return next;
    });
    try {
      await inspectSession(targetId);
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to inspect webpage';
      setInspectErrorBySession((prev) => ({ ...prev, [targetId]: msg }));
    } finally {
      setBusyAction(null);
    }
  };

  const handleStopSession = async () => {
    if (!selected) return;
    setBusyAction('stop');
    try {
      await stopSession(selected.id);
    } finally {
      setBusyAction(null);
    }
  };

  const handleRefreshHistory = async () => {
    setBusyAction('history');
    try {
      await refreshSessions();
    } finally {
      setBusyAction(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="font-display text-2xl font-bold text-white">Browser Control</h1>
          <p className="mt-1 text-sm text-zinc-400">
            Start, navigate, refresh, inspect, and stop live Chromium sessions.
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <StatusBadge
            label={isBackendConnected ? 'Backend Connected' : 'Backend Offline'}
            tone={isBackendConnected ? 'emerald' : 'rose'}
            pulse={isBackendConnected}
          />
          <select
            aria-label="Browser Engine"
            value={selectedEngine}
            onChange={(e) => setSelectedEngine(e.target.value)}
            className="rounded-xl border border-white/10 bg-black/50 px-3 py-2 text-xs text-zinc-100 focus:border-emerald-500/50 focus:outline-none"
          >
            {(engines.length > 0
              ? engines
              : [
                  { engine: 'chromium', displayName: 'Chromium', available: true },
                  { engine: 'firefox', displayName: 'Firefox', available: false },
                  { engine: 'webkit', displayName: 'WebKit', available: false },
                  { engine: 'msedge', displayName: 'Microsoft Edge', available: false },
                ]
            ).map((eng) => (
              <option key={eng.engine} value={eng.engine}>
                {eng.displayName} {eng.available ? '' : '(Unavailable)'}
              </option>
            ))}
          </select>
          <button
            type="button"
            disabled={!isBackendConnected || busyAction === 'start'}
            onClick={() => void handleStartSession()}
            className="inline-flex items-center gap-2 rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 transition-colors hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-40"
          >
            <Plus className="h-3.5 w-3.5" />
            {busyAction === 'start' ? 'Starting…' : 'Start Browser'}
          </button>
        </div>
      </div>

      {/* Active Sessions & Live Controls */}
      {!isBackendConnected ? (
        <GlassCard>
          <EmptyState
            icon={Globe}
            title="Backend offline"
            description="Connect the FastAPI backend to start and control live Chromium sessions. No mock sessions are shown."
          />
        </GlassCard>
      ) : activeSessions.length === 0 || !selected ? (
        <GlassCard>
          <EmptyState
            icon={Globe}
            title="No active browser sessions"
            description="Click Start Browser above or run an autonomous task to launch an isolated Chromium session."
          />
        </GlassCard>
      ) : (
        <div className="grid gap-6 lg:grid-cols-12">
          {/* Active Sessions List */}
          <GlassCard className="lg:col-span-4 p-4 space-y-2.5">
            <div className="flex items-center justify-between px-1">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-zinc-400">
                Active Sessions ({activeSessions.length})
              </span>
              <button
                type="button"
                onClick={() => void handleRefreshHistory()}
                disabled={busyAction === 'history'}
                className="inline-flex items-center gap-1 text-[11px] text-zinc-400 hover:text-zinc-200 disabled:opacity-40"
              >
                <RefreshCw
                  className={`h-3 w-3 ${busyAction === 'history' ? 'animate-spin' : ''}`}
                />
                Sync
              </button>
            </div>

            {activeSessions.map((sess) => {
              const isSelected = sess.id === selected.id;
              return (
                <button
                  key={sess.id}
                  type="button"
                  onClick={() => setSelectedId(sess.id)}
                  className={`w-full rounded-xl border p-3.5 text-left transition-all ${
                    isSelected
                      ? 'border-emerald-500/35 bg-emerald-500/[0.09]'
                      : 'border-white/[0.06] bg-white/[0.02] hover:bg-white/[0.04]'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="truncate font-mono text-xs font-semibold text-white">
                      {sess.id}
                    </span>
                    <StatusBadge label={sess.status.toUpperCase()} tone="emerald" pulse />
                  </div>
                  <div className="mt-1 flex items-center justify-between text-[11px] text-zinc-400">
                    <span>{sess.engine}</span>
                    <span className="truncate pl-2 text-zinc-500">{sess.label}</span>
                  </div>
                  <div className="mt-1.5 truncate text-[11px] text-emerald-300/90">
                    {sess.currentUrl || 'Ready for navigation'}
                  </div>
                </button>
              );
            })}
          </GlassCard>

          {/* Active Viewport & Browser Actions */}
          <GlassCard elevated className="lg:col-span-8 p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.06] pb-4">
              <div>
                <div className="flex items-center gap-2">
                  <Monitor className="h-4 w-4 text-emerald-400" />
                  <h2 className="font-display text-sm font-semibold text-white">
                    {selected.engine} • <span className="font-mono">{selected.id}</span>
                  </h2>
                </div>
                <p className="mt-0.5 text-xs text-zinc-400">
                  Status: <span className="text-emerald-300">{selected.status}</span> • Last
                  heartbeat: {formatTimestamp(selected.lastHeartbeat)}
                </p>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => void handleRefreshPage()}
                  disabled={busyAction !== null}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-white/[0.08] disabled:opacity-40"
                >
                  <RotateCw
                    className={`h-3.5 w-3.5 ${busyAction === 'refresh' ? 'animate-spin' : ''}`}
                  />
                  Refresh
                </button>

                <button
                  type="button"
                  onClick={() => void handleInspectPage()}
                  disabled={busyAction !== null}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3 py-1.5 text-xs font-medium text-emerald-200 hover:bg-emerald-500/20 disabled:opacity-40"
                >
                  <Eye className="h-3.5 w-3.5" />
                  Inspect
                </button>

                <button
                  type="button"
                  onClick={() => void handleCaptureScreenshot()}
                  disabled={busyAction !== null}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-white/[0.08] disabled:opacity-40"
                >
                  <Camera className="h-3.5 w-3.5" />
                  {busyAction === 'screenshot' ? 'Capturing…' : 'Screenshot'}
                </button>

                <button
                  type="button"
                  onClick={() => void handleStopSession()}
                  disabled={busyAction !== null}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-1.5 text-xs font-medium text-rose-300 hover:bg-rose-500/20 disabled:opacity-40"
                >
                  <Power className="h-3.5 w-3.5" />
                  Stop
                </button>
              </div>
            </div>

            {/* Navigate Form */}
            <form onSubmit={(e) => void handleNavigate(e)} className="flex gap-2">
              <input
                type="text"
                value={urlInput}
                onChange={(e) => setUrlInput(e.target.value)}
                placeholder="https://example.com"
                aria-label="Navigate URL"
                className="flex-1 rounded-xl border border-white/10 bg-black/50 px-3.5 py-2 text-xs text-zinc-100 placeholder:text-zinc-500 focus:border-emerald-500/50 focus:outline-none"
              />
              <button
                type="submit"
                disabled={!urlInput.trim() || busyAction !== null}
                className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 transition-colors hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-40"
              >
                {busyAction === 'navigate' ? 'Navigating…' : 'Navigate'}
                <ArrowRight className="h-3.5 w-3.5" />
              </button>
            </form>

            {/* Browser Viewport & Inspection Summary */}
            <div className="overflow-hidden rounded-xl border border-white/10 bg-[#050706]">
              <div className="flex items-center gap-2 border-b border-white/[0.07] bg-white/[0.03] px-3.5 py-2">
                <div className="flex gap-1.5">
                  <span className="h-2.5 w-2.5 rounded-full bg-zinc-700" />
                  <span className="h-2.5 w-2.5 rounded-full bg-zinc-700" />
                  <span className="h-2.5 w-2.5 rounded-full bg-zinc-700" />
                </div>
                <div className="ml-2 flex-1 truncate rounded-md border border-white/[0.06] bg-black/50 px-3 py-1 text-xs text-zinc-300">
                  {selected.currentUrl || 'Ready for navigation'}
                </div>
              </div>

              <div className="flex min-h-[200px] flex-col items-center justify-center p-6 text-center">
                <div className="flex h-11 w-11 items-center justify-center rounded-2xl border border-emerald-500/25 bg-emerald-500/10 text-emerald-300">
                  <Shield className="h-5 w-5" />
                </div>
                <h3 className="mt-3 font-display text-sm font-semibold text-white">
                  {selected.pageTitle || 'Managed Browser Session Active'}
                </h3>
                <p className="mt-1 max-w-md text-xs leading-relaxed text-zinc-400">
                  {selected.currentUrl
                    ? `Active webpage: ${selected.currentUrl}`
                    : 'Enter a URL above and click Navigate, or run a task from Task Centre.'}
                </p>

                <div className="mt-4 text-xs text-zinc-500">
                  Current task status:{' '}
                  <span className="font-medium text-zinc-300">
                    {activeTask ? activeTask.status.replace('_', ' ') : 'Idle'}
                  </span>
                </div>
              </div>
            </div>

            {/* Dedicated DOM Inspection Panel */}
            <div className="rounded-xl border border-white/[0.08] bg-black/35 p-4">
              <div className="flex items-center justify-between gap-2 border-b border-white/[0.06] pb-2.5">
                <div className="flex items-center gap-2">
                  <Eye className="h-3.5 w-3.5 text-emerald-400" />
                  <h3 className="text-xs font-semibold uppercase tracking-wider text-zinc-300">
                    DOM Inspection
                  </h3>
                </div>
                {busyAction === 'inspect' && (
                  <span className="text-[11px] text-emerald-300">Inspecting…</span>
                )}
              </div>

              {inspectError ? (
                <div className="mt-3 rounded-lg border border-rose-500/30 bg-rose-500/10 px-3 py-2 text-xs text-rose-200">
                  {inspectError}
                </div>
              ) : inspectedDom ? (
                <div className="mt-3 space-y-3">
                  <div className="space-y-1 text-xs">
                    <div className="font-semibold text-white">
                      {inspectedDom.title || selected.pageTitle || 'Untitled Page'}
                    </div>
                    <div className="truncate font-mono text-[11px] text-emerald-300/90">
                      {inspectedDom.url || selected.currentUrl || '—'}
                    </div>
                  </div>
                  <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
                    {[
                      ['Headings', inspectedDom.headings],
                      ['Links', inspectedDom.links],
                      ['Inputs', inspectedDom.inputs],
                      ['Buttons', inspectedDom.buttons],
                      ['Tables', inspectedDom.tables],
                    ].map(([label, count]) => (
                      <div
                        key={String(label)}
                        className="rounded-lg border border-white/[0.07] bg-white/[0.03] px-3 py-2"
                      >
                        <div className="text-[10px] uppercase tracking-wider text-zinc-400">
                          {label}
                        </div>
                        <div className="mt-0.5 font-mono text-sm font-semibold text-white">
                          {count}
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              ) : (
                <p className="mt-3 text-xs text-zinc-500">
                  Click Inspect above to capture live DOM metrics for this session.
                </p>
              )}
            </div>

            {screenshot && screenshot.sessionId === selected.id && (
              <div className="rounded-xl border border-white/[0.07] bg-black/40 p-4 space-y-2.5">
                <div className="flex items-center justify-between text-xs">
                  <span className="font-semibold text-white">
                    Live Screenshot ({screenshot.pageTitle || screenshot.currentUrl || 'Page'})
                  </span>
                  <span className="font-mono text-[11px] text-zinc-400">
                    {formatTimestamp(screenshot.capturedAt)}
                  </span>
                </div>
                <img
                  src={`data:${screenshot.mimeType};base64,${screenshot.imageBase64}`}
                  alt={`Screenshot of ${screenshot.currentUrl}`}
                  className="max-h-72 w-full rounded-lg border border-white/10 object-contain bg-black"
                />
              </div>
            )}
          </GlassCard>
        </div>
      )}

      {/* Cross-Browser Intelligence */}
      <GlassCard className="p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.06] pb-3">
          <div className="flex items-center gap-2">
            <Layers className="h-4 w-4 text-emerald-400" />
            <h2 className="font-display text-sm font-semibold text-white">
              Cross-Browser Intelligence
            </h2>
          </div>
          <span className="text-xs text-zinc-400">
            Verify real navigation and DOM extraction across genuine browser engines.
          </span>
        </div>

        <form onSubmit={(e) => void handleRunCrossBrowser(e)} className="space-y-3">
          <div className="flex flex-wrap gap-2">
            <input
              type="text"
              value={crossBrowserUrl}
              onChange={(e) => setCrossBrowserUrl(e.target.value)}
              placeholder="https://example.com"
              className="flex-1 min-w-[220px] rounded-xl border border-white/10 bg-black/50 px-3.5 py-2 text-xs text-zinc-100 placeholder:text-zinc-500 focus:border-emerald-500/50 focus:outline-none"
            />
            <button
              type="submit"
              disabled={!isBackendConnected || crossBrowserRunning || crossBrowserEngines.length === 0}
              className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
            >
              <Play className="h-3.5 w-3.5" />
              {crossBrowserRunning ? 'Running Check…' : 'Run Cross-Browser Check'}
            </button>
          </div>

          <div className="flex flex-wrap gap-3 text-xs text-zinc-300">
            {['chromium', 'firefox', 'webkit', 'msedge'].map((engKey) => {
              const info = engines.find((i) => i.engine === engKey);
              const checked = crossBrowserEngines.includes(engKey);
              return (
                <label key={engKey} className="inline-flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={(e) => {
                      if (e.target.checked) {
                        setCrossBrowserEngines((prev) => [...prev, engKey]);
                      } else {
                        setCrossBrowserEngines((prev) => prev.filter((x) => x !== engKey));
                      }
                    }}
                    className="rounded border-white/20 bg-black/50 text-emerald-500"
                  />
                  <span>{info?.displayName ?? engKey}</span>
                  {info && !info.available && (
                    <span className="text-[10px] text-amber-300">(Unavailable)</span>
                  )}
                </label>
              );
            })}
          </div>
        </form>

        {crossBrowserError && (
          <div className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-3.5 py-2 text-xs text-rose-200">
            {crossBrowserError}
          </div>
        )}

        {crossBrowserReport && (
          <div className="grid gap-3 md:grid-cols-2">
            {crossBrowserReport.results.map((res) => (
              <div
                key={res.engine}
                className="rounded-xl border border-white/[0.07] bg-black/35 p-3.5 space-y-1.5 text-xs"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-white">{res.displayName}</span>
                  <div className="flex items-center gap-2">
                    <span className="font-mono text-[11px] text-zinc-400">
                      {res.durationMs}ms
                    </span>
                    <StatusBadge
                      label={res.status.toUpperCase()}
                      tone={
                        res.status === 'passed'
                          ? 'emerald'
                          : res.status === 'unavailable'
                          ? 'amber'
                          : 'rose'
                      }
                    />
                  </div>
                </div>
                {res.pageTitle && (
                  <div className="text-zinc-200">
                    <span className="text-zinc-400">Title:</span> {res.pageTitle}
                  </div>
                )}
                {res.heading && (
                  <div className="text-zinc-300">
                    <span className="text-zinc-400">Heading:</span> {res.heading}
                  </div>
                )}
                {res.textSnippet && (
                  <div className="text-zinc-400 line-clamp-2">{res.textSnippet}</div>
                )}
                {res.error && <div className="text-rose-300">{res.error}</div>}
              </div>
            ))}
          </div>
        )}
      </GlassCard>

      {/* Session History */}
      <GlassCard className="p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-white/[0.06] pb-3">
          <div className="flex items-center gap-2">
            <History className="h-4 w-4 text-zinc-400" />
            <h2 className="font-display text-sm font-semibold text-white">
              Session History ({historySessions.length})
            </h2>
          </div>

          <button
            type="button"
            disabled={!isBackendConnected || busyAction === 'history'}
            onClick={() => void handleRefreshHistory()}
            className="inline-flex items-center gap-1.5 rounded-xl border border-white/10 bg-white/[0.04] px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-white/[0.08] disabled:opacity-40"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${busyAction === 'history' ? 'animate-spin' : ''}`}
            />
            Refresh History
          </button>
        </div>

        {historySessions.length === 0 ? (
          <p className="py-4 text-center text-xs text-zinc-500">
            No terminated or completed browser sessions recorded yet.
          </p>
        ) : (
          <div className="divide-y divide-white/[0.05]">
            {historySessions.map((sess) => (
              <div
                key={sess.id}
                className="flex flex-col gap-2 py-3 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="min-w-0 space-y-0.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-xs font-semibold text-zinc-200">
                      {sess.id}
                    </span>
                    <span className="text-[11px] text-zinc-400">{sess.engine}</span>
                    <StatusBadge label={sess.status.toUpperCase()} tone="neutral" />
                  </div>
                  <div className="truncate text-[11px] text-zinc-400">
                    {sess.pageTitle ? `${sess.pageTitle} — ` : ''}
                    {sess.currentUrl || 'No URL visited'}
                  </div>
                </div>

                <div className="flex shrink-0 items-center gap-3 text-[11px] text-zinc-500">
                  <span className="inline-flex items-center gap-1">
                    <Clock className="h-3 w-3" />
                    Started: {formatTimestamp(sess.createdAt)}
                  </span>
                  <span>Ended: {formatTimestamp(sess.lastHeartbeat)}</span>
                </div>
              </div>
            ))}
          </div>
        )}
      </GlassCard>
    </div>
  );
};
