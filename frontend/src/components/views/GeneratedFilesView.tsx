import React, { useEffect, useState } from 'react';
import {
  Download,
  ExternalLink,
  FileSpreadsheet,
  Lock,
  LogOut,
  RefreshCw,
  Trash2,
} from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import { EmptyState } from '../ui/EmptyState';
import { GlassCard } from '../ui/GlassCard';
import { StatusBadge } from '../ui/StatusBadge';

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export const GeneratedFilesView: React.FC = () => {
  const {
    authUser,
    authLoading,
    loginUser,
    registerUser,
    logoutUser,
    generatedFiles,
    generatedFilesLoading,
    generatedFilesError,
    refreshGeneratedFiles,
    downloadGeneratedFile,
    deleteGeneratedFile,
    setActiveTaskId,
    setActiveSection,
  } = useOperator();

  const [authMode, setAuthMode] = useState<'login' | 'register'>('login');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [downloadingId, setDownloadingId] = useState<string | null>(null);

  useEffect(() => {
    void refreshGeneratedFiles();
  }, [refreshGeneratedFiles]);

  const handleAuthSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!email.trim() || !password) return;
    if (authMode === 'login') {
      await loginUser(email.trim(), password);
    } else {
      await registerUser(email.trim(), password, displayName.trim() || undefined);
    }
  };

  const handleDownload = async (fileId: string, filename: string) => {
    setDownloadingId(fileId);
    try {
      await downloadGeneratedFile(fileId, filename);
    } finally {
      setDownloadingId(null);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-white">
            Generated Files
          </h1>
          <p className="mt-1 text-sm text-zinc-400">
            Persistent Excel workbooks saved privately to your Z-Operator account.
          </p>
        </div>

        {authUser && (
          <div className="flex items-center gap-2.5">
            <span className="rounded-xl border border-emerald-500/25 bg-emerald-500/10 px-3 py-1.5 text-xs text-emerald-200">
              {authUser.email}
            </span>
            <button
              type="button"
              onClick={() => void refreshGeneratedFiles()}
              disabled={generatedFilesLoading}
              className="inline-flex items-center gap-1.5 rounded-xl border border-white/[0.08] bg-white/[0.03] px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-white/[0.07] disabled:opacity-50"
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${generatedFilesLoading ? 'animate-spin' : ''}`}
              />
              Refresh
            </button>
            <button
              type="button"
              onClick={logoutUser}
              className="inline-flex items-center gap-1.5 rounded-xl border border-white/[0.08] bg-white/[0.03] px-3 py-1.5 text-xs font-medium text-zinc-300 hover:border-rose-500/30 hover:text-rose-200"
            >
              <LogOut className="h-3.5 w-3.5" />
              Sign Out
            </button>
          </div>
        )}
      </div>

      {!authUser && generatedFiles.length === 0 ? (
        <GlassCard className="mx-auto max-w-md p-6">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl border border-emerald-500/30 bg-emerald-500/10 text-emerald-300">
              <Lock className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-white">
                {authMode === 'login' ? 'Sign In to Access Your Files' : 'Create Z-Operator Account'}
              </h2>
              <p className="text-xs text-zinc-400">
                Generated Excel workbooks are private to your authenticated account.
              </p>
            </div>
          </div>

          <form onSubmit={handleAuthSubmit} className="mt-5 space-y-3.5">
            {authMode === 'register' && (
              <div>
                <label className="mb-1 block text-xs font-medium text-zinc-300">
                  Display Name (optional)
                </label>
                <input
                  type="text"
                  value={displayName}
                  onChange={(e) => setDisplayName(e.target.value)}
                  placeholder="Hariharan"
                  className="w-full rounded-xl border border-white/[0.08] bg-black/40 px-3.5 py-2 text-sm text-white placeholder-zinc-500 focus:border-emerald-500/50 focus:outline-none"
                />
              </div>
            )}
            <div>
              <label className="mb-1 block text-xs font-medium text-zinc-300">
                Email
              </label>
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                placeholder="operator@example.com"
                className="w-full rounded-xl border border-white/[0.08] bg-black/40 px-3.5 py-2 text-sm text-white placeholder-zinc-500 focus:border-emerald-500/50 focus:outline-none"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-zinc-300">
                Password
              </label>
              <input
                type="password"
                required
                minLength={6}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="At least 6 characters"
                className="w-full rounded-xl border border-white/[0.08] bg-black/40 px-3.5 py-2 text-sm text-white placeholder-zinc-500 focus:border-emerald-500/50 focus:outline-none"
              />
            </div>

            <button
              type="submit"
              disabled={authLoading}
              className="w-full rounded-xl bg-emerald-500 px-4 py-2 text-sm font-semibold text-zinc-950 transition hover:bg-emerald-400 disabled:opacity-50"
            >
              {authLoading
                ? 'Please wait…'
                : authMode === 'login'
                ? 'Sign In'
                : 'Create Account'}
            </button>
          </form>

          <div className="mt-4 text-center text-xs text-zinc-400">
            {authMode === 'login' ? (
              <button
                type="button"
                onClick={() => setAuthMode('register')}
                className="text-emerald-300 hover:underline"
              >
                Need an account? Register
              </button>
            ) : (
              <button
                type="button"
                onClick={() => setAuthMode('login')}
                className="text-emerald-300 hover:underline"
              >
                Already have an account? Sign In
              </button>
            )}
          </div>
        </GlassCard>
      ) : generatedFilesError ? (
        <GlassCard className="border-rose-500/30 p-5">
          <div className="text-sm font-medium text-rose-200">{generatedFilesError}</div>
        </GlassCard>
      ) : generatedFilesLoading && generatedFiles.length === 0 ? (
        <GlassCard className="p-8 text-center text-sm text-zinc-400">
          Loading your generated Excel files…
        </GlassCard>
      ) : generatedFiles.length === 0 ? (
        <GlassCard className="p-6">
          <EmptyState
            icon={FileSpreadsheet}
            title="No generated Excel files yet"
            description="Run an Excel creation or Cross-Website Excel export task while signed in to save workbooks permanently here."
          />
        </GlassCard>
      ) : (
        <GlassCard className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-white/[0.06] bg-white/[0.02] text-xs uppercase tracking-wider text-zinc-400">
                <tr>
                  <th className="px-4 py-3">File Name</th>
                  <th className="px-4 py-3">Type</th>
                  <th className="px-4 py-3">Size</th>
                  <th className="px-4 py-3">Created</th>
                  <th className="px-4 py-3">Related Task</th>
                  <th className="px-4 py-3">Storage</th>
                  <th className="px-4 py-3 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/[0.05]">
                {generatedFiles.map((file) => (
                  <tr key={file.id} className="hover:bg-white/[0.02]">
                    <td className="px-4 py-3 font-medium text-white">
                      <div className="flex items-center gap-2">
                        <FileSpreadsheet className="h-4 w-4 shrink-0 text-emerald-400" />
                        <span className="truncate max-w-[260px]">{file.originalFilename}</span>
                      </div>
                    </td>
                    <td className="px-4 py-3 uppercase text-xs text-zinc-300">
                      {file.fileType}
                    </td>
                    <td className="px-4 py-3 text-xs text-zinc-300">
                      {formatBytes(file.sizeBytes)}
                    </td>
                    <td className="px-4 py-3 text-xs text-zinc-400">
                      {new Date(file.createdAt).toLocaleString()}
                    </td>
                    <td className="px-4 py-3 text-xs">
                      {file.taskId ? (
                        <button
                          type="button"
                          onClick={() => {
                            setActiveTaskId(file.taskId ?? null);
                            setActiveSection('execution-verification');
                          }}
                          className="inline-flex items-center gap-1 text-emerald-300 hover:underline"
                        >
                          <span>{file.taskId}</span>
                          <ExternalLink className="h-3 w-3" />
                        </button>
                      ) : (
                        <span className="text-zinc-500">—</span>
                      )}
                    </td>
                    <td className="px-4 py-3">
                      <StatusBadge
                        label={
                          file.storageStatus === 'stored_supabase'
                            ? 'Supabase Private'
                            : 'Local Storage'
                        }
                        tone={file.storageStatus === 'stored_supabase' ? 'emerald' : 'mint'}
                      />
                    </td>
                    <td className="px-4 py-3 text-right">
                      <div className="inline-flex items-center gap-2">
                        <button
                          type="button"
                          disabled={downloadingId === file.id}
                          onClick={() => void handleDownload(file.id, file.originalFilename)}
                          className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-xs font-semibold text-emerald-200 hover:bg-emerald-500/20 disabled:opacity-50"
                        >
                          <Download className="h-3.5 w-3.5" />
                          {downloadingId === file.id ? 'Downloading…' : 'Download'}
                        </button>
                        <button
                          type="button"
                          onClick={() => void deleteGeneratedFile(file.id)}
                          title="Delete generated file"
                          aria-label={`Delete ${file.originalFilename}`}
                          className="rounded-lg border border-white/[0.08] bg-white/[0.03] p-1.5 text-zinc-400 hover:border-rose-500/30 hover:text-rose-300"
                        >
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </GlassCard>
      )}
    </div>
  );
};
