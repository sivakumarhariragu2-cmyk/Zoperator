import React, { useEffect, useState } from 'react';
import { CheckCircle2, RefreshCw, Server, Shield, Sliders } from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import type { AppSettings, ExecutionMode } from '../../types/zoperator';
import { Modal } from '../ui/Modal';
import { StatusBadge } from '../ui/StatusBadge';

export const SettingsModal: React.FC = () => {
  const { settings, updateSettings, settingsOpen, setSettingsOpen, systemHealth, refreshConnection } =
    useOperator();

  const [draft, setDraft] = useState<AppSettings>(settings);

  useEffect(() => {
    if (settingsOpen) setDraft(settings);
  }, [settings, settingsOpen]);

  const handleSave = (e: React.FormEvent) => {
    e.preventDefault();
    updateSettings(draft);
    setSettingsOpen(false);
  };

  return (
    <Modal
      open={settingsOpen}
      onClose={() => setSettingsOpen(false)}
      title="Operator Settings"
      subtitle="Configure FastAPI endpoints, browser defaults, and verification policy."
    >
      <form onSubmit={handleSave} className="space-y-6">
        {/* Backend Endpoints */}
        <section className="space-y-3">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-emerald-300">
              <Server className="h-3.5 w-3.5" />
              FastAPI Backend Connection
            </div>
            <StatusBadge
              label={systemHealth.status === 'connected' ? 'Connected' : 'Disconnected'}
              tone={systemHealth.status === 'connected' ? 'emerald' : 'amber'}
            />
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block">
              <span className="text-xs font-medium text-zinc-300">REST API Base URL</span>
              <input
                type="url"
                value={draft.apiBaseUrl}
                onChange={(e) => setDraft({ ...draft, apiBaseUrl: e.target.value })}
                placeholder="http://localhost:8000"
                className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 font-mono text-xs text-white outline-none transition-colors focus:border-emerald-500/50"
              />
            </label>
            <label className="block">
              <span className="text-xs font-medium text-zinc-300">WebSocket Stream URL</span>
              <input
                type="text"
                value={draft.wsBaseUrl}
                onChange={(e) => setDraft({ ...draft, wsBaseUrl: e.target.value })}
                placeholder="ws://localhost:8000"
                className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 font-mono text-xs text-white outline-none transition-colors focus:border-emerald-500/50"
              />
            </label>
          </div>

          <div className="flex items-center justify-between rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-2.5">
            <span className="text-xs text-zinc-400">
              Health endpoint: <code className="text-zinc-200">GET /api/health</code>
            </span>
            <button
              type="button"
              onClick={() => void refreshConnection()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-xs font-medium text-emerald-300 transition-colors hover:bg-emerald-500/20"
            >
              <RefreshCw className="h-3 w-3" />
              Test Now
            </button>
          </div>
        </section>

        {/* Execution Defaults */}
        <section className="space-y-3 border-t border-white/[0.07] pt-5">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-emerald-300">
            <Sliders className="h-3.5 w-3.5" />
            Execution Defaults
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block">
              <span className="text-xs font-medium text-zinc-300">Default Autonomy Mode</span>
              <select
                value={draft.defaultMode}
                onChange={(e) =>
                  setDraft({ ...draft, defaultMode: e.target.value as ExecutionMode })
                }
                className="mt-1.5 w-full rounded-xl border border-white/10 bg-[#0b0f0d] px-3 py-2 text-xs text-white outline-none focus:border-emerald-500/50"
              >
                <option value="autonomous">Autonomous</option>
                <option value="supervised">Supervised (Pause on Risk)</option>
                <option value="verify-only">Verify-Only (Read-Only)</option>
              </select>
            </label>

            <label className="block">
              <span className="text-xs font-medium text-zinc-300">Max Steps Per Task</span>
              <input
                type="number"
                min={5}
                max={100}
                value={draft.maxStepsPerTask}
                onChange={(e) =>
                  setDraft({ ...draft, maxStepsPerTask: Number(e.target.value) || 25 })
                }
                className="mt-1.5 w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 font-mono text-xs text-white outline-none focus:border-emerald-500/50"
              />
            </label>
          </div>
        </section>

        {/* Safety & Preview Controls */}
        <section className="space-y-3 border-t border-white/[0.07] pt-5">
          <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-emerald-300">
            <Shield className="h-3.5 w-3.5" />
            Verification & Preview Policy
          </div>

          <label className="flex cursor-pointer items-center justify-between rounded-xl border border-white/[0.06] bg-white/[0.02] px-4 py-3">
            <div>
              <div className="text-xs font-medium text-zinc-200">Headless Browser Execution</div>
              <div className="text-[11px] text-zinc-400">
                Run Chromium contexts headless unless interactive takeover is requested.
              </div>
            </div>
            <input
              type="checkbox"
              checked={draft.headlessBrowser}
              onChange={(e) => setDraft({ ...draft, headlessBrowser: e.target.checked })}
              className="h-4 w-4 accent-emerald-500"
            />
          </label>

          <label className="flex cursor-pointer items-center justify-between rounded-xl border border-white/[0.06] bg-white/[0.02] px-4 py-3">
            <div>
              <div className="text-xs font-medium text-zinc-200">Strict DOM & Visual Verification</div>
              <div className="text-[11px] text-zinc-400">
                Require post-action assertions before marking a task completed.
              </div>
            </div>
            <input
              type="checkbox"
              checked={draft.strictVerification}
              onChange={(e) => setDraft({ ...draft, strictVerification: e.target.checked })}
              className="h-4 w-4 accent-emerald-500"
            />
          </label>

          <label className="flex cursor-pointer items-center justify-between rounded-xl border border-white/[0.06] bg-white/[0.02] px-4 py-3">
            <div>
              <div className="text-xs font-medium text-zinc-200">
                Allow Labelled UI Preview Simulation
              </div>
              <div className="text-[11px] text-zinc-400">
                When FastAPI is offline, allow local UI preview runs clearly badged as simulations.
              </div>
            </div>
            <input
              type="checkbox"
              checked={draft.allowPreviewSimulation}
              onChange={(e) =>
                setDraft({ ...draft, allowPreviewSimulation: e.target.checked })
              }
              className="h-4 w-4 accent-emerald-500"
            />
          </label>
        </section>

        <div className="flex items-center justify-end gap-2.5 border-t border-white/[0.07] pt-4">
          <button
            type="button"
            onClick={() => setSettingsOpen(false)}
            className="rounded-xl border border-white/10 px-4 py-2 text-xs font-medium text-zinc-300 hover:bg-white/[0.05]"
          >
            Cancel
          </button>
          <button
            type="submit"
            className="inline-flex items-center gap-1.5 rounded-xl bg-emerald-500 px-4 py-2 text-xs font-semibold text-zinc-950 transition-colors hover:bg-emerald-400"
          >
            <CheckCircle2 className="h-3.5 w-3.5" />
            Save Preferences
          </button>
        </div>
      </form>
    </Modal>
  );
};
