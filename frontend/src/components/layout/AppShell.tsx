import React, { useEffect, useRef, useState } from 'react';
import { AnimatePresence, motion } from 'framer-motion';
import {
  Activity,
  ChevronDown,
  FileBarChart2,
  FileSpreadsheet,
  FileText,
  GitBranch,
  Globe,
  Layers,
  LayoutDashboard,
  ListChecks,
  Mail,
  Menu,
  RefreshCw,
  Settings,
  ShieldCheck,
  Unlink,
  User,
  X,
} from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import type { NavSection } from '../../types/zoperator';
import { ZOperatorLogo } from '../brand/ZOperatorLogo';
import { StatusBadge } from '../ui/StatusBadge';

interface NavItem {
  id: NavSection;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
  badge?: string;
}

const NAV_ITEMS: NavItem[] = [
  { id: 'dashboard', label: 'Dashboard', icon: LayoutDashboard },
  { id: 'task-centre', label: 'Task Centre', icon: ListChecks },
  { id: 'workflows', label: 'Workflows', icon: GitBranch },
  { id: 'browser-control', label: 'Browser Control', icon: Globe },
  { id: 'execution-verification', label: 'Execution & Verification', icon: ShieldCheck },
  { id: 'reports-history', label: 'Reports & History', icon: FileBarChart2 },
  { id: 'document-intelligence', label: 'Document Intelligence', icon: FileText },
  { id: 'generated-files', label: 'Generated Files', icon: FileSpreadsheet },
  { id: 'cross-website', label: 'Cross-Website Intelligence', icon: Layers },
];

export const AppShell: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const {
    activeSection,
    setActiveSection,
    systemHealth,
    refreshConnection,
    tasks,
    setSettingsOpen,
    toasts,
    dismissToast,
    gmailStatus,
    gmailBusy,
    connectGmail,
    disconnectGmail,
    authUser,
    logoutUser,
  } = useOperator();

  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [profileMenuOpen, setProfileMenuOpen] = useState(false);
  const profileRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const handleClickOutside = (e: MouseEvent) => {
      if (profileRef.current && !profileRef.current.contains(e.target as Node)) {
        setProfileMenuOpen(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  const runningCount = tasks.filter((t) => t.status === 'running').length;

  const connectionBadge = (() => {
    switch (systemHealth.status) {
      case 'connected':
        return { label: 'FastAPI Connected', tone: 'emerald' as const, pulse: true };
      case 'connecting':
        return { label: 'Checking Engine…', tone: 'mint' as const, pulse: true };
      case 'error':
        return { label: 'Engine Error', tone: 'rose' as const, pulse: false };
      default:
        return { label: 'Backend Offline · Preview', tone: 'amber' as const, pulse: false };
    }
  })();

  const renderNavLinks = (onSelect?: () => void) => (
    <nav aria-label="Primary Navigation" className="space-y-1 px-3">
      {NAV_ITEMS.map((item) => {
        const Icon = item.icon;
        const isActive = activeSection === item.id;
        const showRunningPill = item.id === 'task-centre' && runningCount > 0;

        return (
          <button
            key={item.id}
            type="button"
            onClick={() => {
              setActiveSection(item.id);
              onSelect?.();
            }}
            aria-current={isActive ? 'page' : undefined}
            className={`group relative flex w-full items-center justify-between rounded-xl px-3.5 py-2.5 text-left text-[13px] font-medium transition-all duration-150 ${
              isActive
                ? 'bg-emerald-500/[0.12] text-white border border-emerald-500/25 shadow-[0_0_20px_-8px_rgba(16,185,129,0.45)]'
                : 'text-zinc-400 border border-transparent hover:bg-white/[0.04] hover:text-zinc-100'
            }`}
          >
            <span className="flex items-center gap-3 min-w-0">
              <Icon
                className={`h-4 w-4 shrink-0 transition-colors ${
                  isActive ? 'text-emerald-400' : 'text-zinc-500 group-hover:text-zinc-300'
                }`}
              />
              <span className="truncate">{item.label}</span>
            </span>

            {showRunningPill && (
              <span className="ml-2 inline-flex items-center rounded-full bg-emerald-500/20 px-2 py-0.5 font-mono text-[10px] font-semibold text-emerald-300">
                {runningCount}
              </span>
            )}
          </button>
        );
      })}
    </nav>
  );

  return (
    <div className="relative min-h-screen bg-[#070908] text-[#F1F5F3]">
      {/* Clean Obsidian Emerald surface without background light beams or glow blobs */}
      <div className="pointer-events-none fixed inset-0 bg-obsidian-grid opacity-30" />

      <div className="relative z-10 flex min-h-screen">
        {/* Desktop Sidebar */}
        <aside className="hidden lg:flex lg:w-[264px] lg:shrink-0 lg:flex-col border-r border-white/[0.06] bg-[#090c0a]/90 backdrop-blur-xl">
          <div className="flex h-16 items-center border-b border-white/[0.06] px-5">
            <ZOperatorLogo size="sm" />
          </div>

          <div className="flex-1 overflow-y-auto py-5">
            <div className="mb-2.5 px-6 text-[10px] font-semibold uppercase tracking-[0.14em] text-zinc-500">
              Control Plane
            </div>
            {renderNavLinks()}
          </div>

          {/* Connection status footer inside sidebar */}
          <div className="border-t border-white/[0.06] p-4">
            <div className="rounded-xl border border-white/[0.06] bg-white/[0.02] p-3">
              <div className="flex items-center justify-between">
                <span className="text-[11px] font-medium text-zinc-400">Engine Link</span>
                <button
                  type="button"
                  onClick={() => void refreshConnection()}
                  title="Test FastAPI connection"
                  className="rounded-md p-1 text-zinc-400 transition-colors hover:bg-white/[0.06] hover:text-emerald-300"
                >
                  <RefreshCw
                    className={`h-3.5 w-3.5 ${
                      systemHealth.status === 'connecting' ? 'animate-spin text-emerald-400' : ''
                    }`}
                  />
                </button>
              </div>
              <div className="mt-2">
                <StatusBadge
                  label={connectionBadge.label}
                  tone={connectionBadge.tone}
                  pulse={connectionBadge.pulse}
                />
              </div>
              <p className="mt-2 font-mono text-[10px] text-zinc-500 truncate">
                {systemHealth.status === 'connected'
                  ? `Latency ${systemHealth.latencyMs ?? 0}ms · v${systemHealth.backendVersion ?? '1.0'}`
                  : 'FastAPI :8000 not detected'}
              </p>
            </div>
          </div>
        </aside>

        {/* Mobile Drawer */}
        <AnimatePresence>
          {mobileNavOpen && (
            <div className="fixed inset-0 z-50 lg:hidden">
              <motion.div
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                className="fixed inset-0 bg-black/75 backdrop-blur-sm"
                onClick={() => setMobileNavOpen(false)}
              />
              <motion.aside
                initial={{ x: -280 }}
                animate={{ x: 0 }}
                exit={{ x: -280 }}
                transition={{ duration: 0.22, ease: [0.16, 1, 0.3, 1] }}
                className="fixed inset-y-0 left-0 z-10 flex w-[272px] flex-col border-r border-white/[0.08] bg-[#090c0a]"
              >
                <div className="flex h-16 items-center justify-between border-b border-white/[0.06] px-5">
                  <ZOperatorLogo size="sm" />
                  <button
                    type="button"
                    onClick={() => setMobileNavOpen(false)}
                    aria-label="Close navigation"
                    className="rounded-lg p-1.5 text-zinc-400 hover:bg-white/[0.06] hover:text-white"
                  >
                    <X className="h-4 w-4" />
                  </button>
                </div>
                <div className="flex-1 overflow-y-auto py-5">
                  {renderNavLinks(() => setMobileNavOpen(false))}
                </div>
              </motion.aside>
            </div>
          )}
        </AnimatePresence>

        {/* Main Workspace Column */}
        <div className="flex min-w-0 flex-1 flex-col">
          {/* Top Header */}
          <header className="sticky top-0 z-30 flex h-16 items-center justify-between border-b border-white/[0.06] bg-[#070908]/80 px-4 backdrop-blur-xl sm:px-6 lg:px-8">
            <div className="flex items-center gap-3">
              <button
                type="button"
                onClick={() => setMobileNavOpen(true)}
                aria-label="Open navigation menu"
                className="rounded-lg border border-white/[0.08] bg-white/[0.03] p-2 text-zinc-300 hover:bg-white/[0.07] lg:hidden"
              >
                <Menu className="h-4 w-4" />
              </button>

              <div className="hidden sm:flex items-center gap-2 text-xs text-zinc-400">
                <Activity className="h-3.5 w-3.5 text-emerald-400" />
                <span className="font-medium text-zinc-200">
                  {NAV_ITEMS.find((n) => n.id === activeSection)?.label}
                </span>
              </div>
            </div>

            <div className="flex items-center gap-3">
              {gmailStatus.connected ? (
                <div className="hidden sm:flex items-center gap-1.5 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-[11px] font-medium text-emerald-200">
                  <Mail className="h-3.5 w-3.5 text-emerald-400" />
                  <span className="max-w-[160px] truncate">{gmailStatus.email ?? 'Gmail Connected'}</span>
                  <button
                    type="button"
                    disabled={gmailBusy}
                    onClick={() => void disconnectGmail()}
                    title="Disconnect Gmail"
                    aria-label="Disconnect Gmail"
                    className="ml-1 rounded p-0.5 text-emerald-300/70 hover:bg-white/10 hover:text-rose-300 disabled:opacity-40"
                  >
                    <Unlink className="h-3 w-3" />
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  disabled={gmailBusy}
                  onClick={() => void connectGmail()}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3 py-1.5 text-xs font-semibold text-emerald-200 transition-colors hover:bg-emerald-500/20 disabled:opacity-40"
                >
                  <Mail className="h-3.5 w-3.5 text-emerald-400" />
                  Connect Gmail
                </button>
              )}

              <div className="hidden md:block">
                <StatusBadge
                  label={connectionBadge.label}
                  tone={connectionBadge.tone}
                  pulse={connectionBadge.pulse}
                />
              </div>

              {/* Profile Menu (contains Settings) */}
              <div className="relative" ref={profileRef}>
                <button
                  type="button"
                  onClick={() => setProfileMenuOpen((v) => !v)}
                  aria-expanded={profileMenuOpen}
                  aria-haspopup="menu"
                  className="flex items-center gap-2.5 rounded-xl border border-white/[0.08] bg-white/[0.03] px-2.5 py-1.5 text-left transition-colors hover:border-emerald-500/30 hover:bg-white/[0.06]"
                >
                  <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-gradient-to-br from-emerald-500/25 to-emerald-700/20 border border-emerald-400/30 text-emerald-300">
                    <User className="h-3.5 w-3.5" />
                  </div>
                  <div className="hidden sm:block leading-tight">
                    <div className="text-xs font-medium text-zinc-100">
                      {authUser?.displayName || authUser?.email || 'Operator'}
                    </div>
                    <div className="text-[10px] text-zinc-400">
                      {authUser ? 'Signed In' : 'Workspace Admin'}
                    </div>
                  </div>
                  <ChevronDown className="h-3.5 w-3.5 text-zinc-400" />
                </button>

                <AnimatePresence>
                  {profileMenuOpen && (
                    <motion.div
                      initial={{ opacity: 0, y: 6, scale: 0.98 }}
                      animate={{ opacity: 1, y: 0, scale: 1 }}
                      exit={{ opacity: 0, y: 4, scale: 0.98 }}
                      transition={{ duration: 0.14 }}
                      role="menu"
                      className="obsidian-glass-elevated absolute right-0 mt-2 w-60 rounded-xl p-1.5 shadow-2xl"
                    >
                      <div className="border-b border-white/[0.06] px-3 py-2.5">
                        <div className="text-xs font-semibold text-white">Z-Operator Console</div>
                        <div className="mt-0.5 font-mono text-[11px] text-zinc-400">
                          FastAPI Integration Ready
                        </div>
                      </div>

                      <div className="py-1">
                        <button
                          type="button"
                          role="menuitem"
                          onClick={() => {
                            setProfileMenuOpen(false);
                            setSettingsOpen(true);
                          }}
                          className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-xs font-medium text-zinc-200 transition-colors hover:bg-emerald-500/12 hover:text-emerald-200"
                        >
                          <Settings className="h-3.5 w-3.5 text-emerald-400" />
                          Settings & Engine Config
                        </button>

                        <button
                          type="button"
                          role="menuitem"
                          onClick={() => {
                            setProfileMenuOpen(false);
                            setActiveSection('generated-files');
                          }}
                          className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-xs font-medium text-zinc-200 transition-colors hover:bg-emerald-500/12 hover:text-emerald-200"
                        >
                          <FileSpreadsheet className="h-3.5 w-3.5 text-emerald-400" />
                          {authUser ? 'Generated Files (Signed In)' : 'Sign In / Generated Files'}
                        </button>

                        {authUser && (
                          <button
                            type="button"
                            role="menuitem"
                            onClick={() => {
                              setProfileMenuOpen(false);
                              logoutUser();
                            }}
                            className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-xs font-medium text-zinc-300 transition-colors hover:bg-rose-500/10 hover:text-rose-200"
                          >
                            <Unlink className="h-3.5 w-3.5 text-zinc-400" />
                            Sign Out ({authUser.email})
                          </button>
                        )}

                        <button
                          type="button"
                          role="menuitem"
                          onClick={() => {
                            setProfileMenuOpen(false);
                            void refreshConnection();
                          }}
                          className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-xs font-medium text-zinc-300 transition-colors hover:bg-white/[0.05] hover:text-white"
                        >
                          <RefreshCw className="h-3.5 w-3.5 text-zinc-400" />
                          Probe FastAPI Health
                        </button>
                      </div>
                    </motion.div>
                  )}
                </AnimatePresence>
              </div>
            </div>
          </header>

          {/* Page Content */}
          <main className="flex-1 px-4 py-6 sm:px-6 lg:px-8">
            <div className="mx-auto max-w-[1380px]">{children}</div>
          </main>
        </div>
      </div>

      {/* Toast Notifications */}
      <div
        aria-live="polite"
        className="pointer-events-none fixed bottom-4 right-4 z-50 flex w-full max-w-sm flex-col gap-2 px-4 sm:px-0"
      >
        <AnimatePresence>
          {toasts.map((toast) => (
            <motion.div
              key={toast.id}
              initial={{ opacity: 0, y: 12, scale: 0.97 }}
              animate={{ opacity: 1, y: 0, scale: 1 }}
              exit={{ opacity: 0, y: 8, scale: 0.97 }}
              className="pointer-events-auto obsidian-glass-elevated flex items-start justify-between gap-3 rounded-xl px-4 py-3"
            >
              <div className="min-w-0">
                <div className="text-xs font-semibold text-white">{toast.title}</div>
                {toast.description && (
                  <p className="mt-0.5 text-[11px] text-zinc-400">{toast.description}</p>
                )}
              </div>
              <button
                type="button"
                onClick={() => dismissToast(toast.id)}
                aria-label="Dismiss notification"
                className="rounded p-1 text-zinc-500 hover:text-white"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </motion.div>
          ))}
        </AnimatePresence>
      </div>
    </div>
  );
};
