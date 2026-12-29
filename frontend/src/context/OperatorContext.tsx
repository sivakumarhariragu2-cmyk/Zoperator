import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import {
  buildPreviewSteps,
  buildPreviewVerifications,
  UI_PREVIEW_SESSION,
} from '../data/previewData';
import { ApiError, apiClient, resolveDefaultEndpoints } from '../services/api';
import type {
  AppSettings,
  AuthUser,
  BrowserEngineChoice,
  BrowserSession,
  BrowserSessionDomSummary,
  BrowserSessionScreenshot,
  ExecutionMode,
  ExtensionPairStart,
  ExtensionStatus,
  GeneratedFileItem,
  GmailStatus,
  NavSection,
  SaveTaskAsWorkflowInput,
  SystemHealth,
  TaskAuthResumeResult,
  TaskContinueResult,
  TaskReplayResult,
  TaskRun,
  WorkflowCreateInput,
  WorkflowRunInput,
  WorkflowRunResult,
  WorkflowTemplate,
  WorkflowUpdateInput,
} from '../types/zoperator';

const SETTINGS_STORAGE_KEY = 'zoperator.settings.v1';

const { apiBaseUrl: ENV_API_BASE_URL, wsBaseUrl: ENV_WS_BASE_URL } =
  resolveDefaultEndpoints();

const DEFAULT_SETTINGS: AppSettings = {
  apiBaseUrl: ENV_API_BASE_URL,
  wsBaseUrl: ENV_WS_BASE_URL,
  defaultMode: 'autonomous',
  headlessBrowser: true,
  strictVerification: true,
  maxStepsPerTask: 25,
  allowPreviewSimulation: true,
};

function isLocalhostEndpoint(url?: string): boolean {
  return (
    !url ||
    url === 'http://localhost:8000' ||
    url === 'http://127.0.0.1:8000' ||
    url === 'http://127.0.0.1:8001'
  );
}

function loadSettings(): AppSettings {
  const defaults = resolveDefaultEndpoints();
  try {
    const raw = localStorage.getItem(SETTINGS_STORAGE_KEY);
    if (!raw) {
      return {
        ...DEFAULT_SETTINGS,
        apiBaseUrl: defaults.apiBaseUrl,
        wsBaseUrl: defaults.wsBaseUrl,
      };
    }
    const parsed = JSON.parse(raw) as Partial<AppSettings>;
    const merged = {
      ...DEFAULT_SETTINGS,
      apiBaseUrl: defaults.apiBaseUrl,
      wsBaseUrl: defaults.wsBaseUrl,
      ...parsed,
    };
    // Upgrade stale localhost defaults when running in Electron or with VITE_API_BASE_URL
    if (
      !isLocalhostEndpoint(defaults.apiBaseUrl) &&
      isLocalhostEndpoint(parsed.apiBaseUrl)
    ) {
      merged.apiBaseUrl = defaults.apiBaseUrl;
      merged.wsBaseUrl = defaults.wsBaseUrl;
    }
    return merged;
  } catch {
    return {
      ...DEFAULT_SETTINGS,
      apiBaseUrl: defaults.apiBaseUrl,
      wsBaseUrl: defaults.wsBaseUrl,
    };
  }
}

export interface ToastMessage {
  id: string;
  title: string;
  description?: string;
  tone: 'emerald' | 'amber' | 'rose' | 'neutral';
}

interface OperatorContextValue {
  activeSection: NavSection;
  setActiveSection: (section: NavSection) => void;
  commandDraft: string;
  setCommandDraft: (value: string) => void;
  executionMode: ExecutionMode;
  setExecutionMode: (mode: ExecutionMode) => void;
  browserEngine: BrowserEngineChoice;
  setBrowserEngine: (engine: BrowserEngineChoice) => void;
  systemHealth: SystemHealth;
  refreshConnection: () => Promise<SystemHealth>;
  refreshData: () => Promise<void>;
  tasks: TaskRun[];
  busyTaskIds: Record<string, boolean>;
  activeTaskId: string | null;
  setActiveTaskId: (id: string | null) => void;
  activeTask: TaskRun | null;
  startTask: (prompt: string, mode?: ExecutionMode) => Promise<void>;
  planTask: (taskId: string) => Promise<void>;
  runTask: (taskId: string) => Promise<void>;
  replayTask: (taskId: string) => Promise<TaskReplayResult | null>;
  replayTaskStep: (taskId: string, stepNumber: number) => Promise<TaskReplayResult | null>;
  continueTask: (taskId: string, command: string) => Promise<TaskContinueResult | null>;
  approveTask: (taskId: string, approve: boolean, stepNumber?: number) => Promise<void>;
  checkTaskAuthStatus: (taskId: string) => Promise<TaskAuthResumeResult | null>;
  submitTaskAnswers: (
    taskId: string,
    answers: Record<string, string | string[]>
  ) => Promise<void>;
  cancelTask: (taskId: string) => Promise<void>;
  deleteTask: (taskId: string) => Promise<void>;
  workflows: WorkflowTemplate[];
  busyWorkflowIds: Record<string, boolean>;
  createWorkflow: (input: WorkflowCreateInput) => Promise<WorkflowTemplate | null>;
  updateWorkflow: (
    workflowId: string,
    input: WorkflowUpdateInput
  ) => Promise<WorkflowTemplate | null>;
  deleteWorkflow: (workflowId: string) => Promise<boolean>;
  runWorkflow: (
    workflowId: string,
    input?: WorkflowRunInput
  ) => Promise<WorkflowRunResult | null>;
  saveTaskAsWorkflow: (
    taskId: string,
    input: SaveTaskAsWorkflowInput
  ) => Promise<WorkflowTemplate | null>;
  sessions: BrowserSession[];
  inspectedDomBySession: Record<string, BrowserSessionDomSummary>;
  startSession: (label?: string, engine?: string) => Promise<BrowserSession | null>;
  inspectSession: (sessionId: string) => Promise<BrowserSession | null>;
  navigateSession: (sessionId: string, url: string) => Promise<BrowserSession | null>;
  refreshSession: (sessionId: string) => Promise<BrowserSession | null>;
  screenshotSession: (sessionId: string) => Promise<BrowserSessionScreenshot | null>;
  interactSession: (
    sessionId: string,
    payload: {
      action: 'click' | 'type' | 'key';
      x?: number;
      y?: number;
      text?: string;
      key?: string;
    }
  ) => Promise<BrowserSessionScreenshot | null>;
  refreshSessions: () => Promise<void>;
  stopSession: (sessionId: string) => Promise<void>;
  controlSession: (
    sessionId: string,
    action: 'pause' | 'resume' | 'terminate' | 'screenshot'
  ) => Promise<void>;
  settings: AppSettings;
  updateSettings: (patch: Partial<AppSettings>) => void;
  settingsOpen: boolean;
  setSettingsOpen: (open: boolean) => void;
  toasts: ToastMessage[];
  dismissToast: (id: string) => void;
  pushToast: (toast: Omit<ToastMessage, 'id'>) => void;
  gmailStatus: GmailStatus;
  authUser: AuthUser | null;
  authLoading: boolean;
  loginUser: (email: string, password: string) => Promise<boolean>;
  registerUser: (email: string, password: string, displayName?: string) => Promise<boolean>;
  logoutUser: () => void;
  generatedFiles: GeneratedFileItem[];
  generatedFilesLoading: boolean;
  generatedFilesError: string | null;
  refreshGeneratedFiles: () => Promise<void>;
  downloadGeneratedFile: (fileId: string, filename: string) => Promise<void>;
  deleteGeneratedFile: (fileId: string) => Promise<void>;
  gmailBusy: boolean;
  refreshGmailStatus: () => Promise<void>;
  connectGmail: () => Promise<void>;
  disconnectGmail: () => Promise<void>;
  extensionStatus: ExtensionStatus;
  refreshExtensionStatus: () => Promise<void>;
  startExtensionPairing: () => Promise<ExtensionPairStart | null>;
  disconnectExtension: () => Promise<void>;
}

const OperatorContext = createContext<OperatorContextValue | undefined>(undefined);

function extractErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    return err.detail ? `${err.message}: ${err.detail}` : err.message;
  }
  if (err instanceof Error) return err.message;
  return fallback;
}

export function OperatorProvider({ children }: { children: React.ReactNode }) {
  const [activeSection, setActiveSection] = useState<NavSection>('dashboard');
  const [settings, setSettings] = useState<AppSettings>(() => loadSettings());
  const [commandDraft, setCommandDraft] = useState('');
  const [executionMode, setExecutionMode] = useState<ExecutionMode>(
    () => loadSettings().defaultMode
  );
  const [browserEngine, setBrowserEngine] = useState<BrowserEngineChoice>('playwright');
  const [systemHealth, setSystemHealth] = useState<SystemHealth>({
    status: 'connecting',
    lastCheckedAt: new Date().toISOString(),
  });
  const [tasks, setTasks] = useState<TaskRun[]>([]);
  const [busyTaskIds, setBusyTaskIds] = useState<Record<string, boolean>>({});
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);
  const [workflows, setWorkflows] = useState<WorkflowTemplate[]>([]);
  const [busyWorkflowIds, setBusyWorkflowIds] = useState<Record<string, boolean>>({});
  const [sessions, setSessions] = useState<BrowserSession[]>([UI_PREVIEW_SESSION]);
  const [inspectedDomBySession, setInspectedDomBySession] = useState<
    Record<string, BrowserSessionDomSummary>
  >({});
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const [gmailStatus, setGmailStatus] = useState<GmailStatus>({
    configured: false,
    connected: false,
    email: null,
    scopes: [],
    tokenExpired: false,
    message: null,
  });
  const [gmailBusy, setGmailBusy] = useState(false);
  const [extensionStatus, setExtensionStatus] = useState<ExtensionStatus>({ connected: false });
  const [authUser, setAuthUser] = useState<AuthUser | null>(null);
  const [authLoading, setAuthLoading] = useState(false);
  const [generatedFiles, setGeneratedFiles] = useState<GeneratedFileItem[]>([]);
  const [generatedFilesLoading, setGeneratedFilesLoading] = useState(false);
  const [generatedFilesError, setGeneratedFilesError] = useState<string | null>(null);

  const previewTimersRef = useRef<number[]>([]);
  const connectionPromiseRef = useRef<Promise<SystemHealth> | null>(null);
  const mountedRef = useRef(true);
  const pollInFlightRef = useRef(false);

  const setTaskBusy = useCallback((taskId: string, busy: boolean) => {
    setBusyTaskIds((prev) => {
      if (busy) return { ...prev, [taskId]: true };
      const next = { ...prev };
      delete next[taskId];
      return next;
    });
  }, []);

  const upsertTask = useCallback((updated: TaskRun) => {
    setTasks((prev) => {
      const exists = prev.some((t) => t.id === updated.id);
      if (exists) {
        return prev.map((t) => (t.id === updated.id ? updated : t));
      }
      return [updated, ...prev];
    });
  }, []);

  const pushToast = useCallback((toast: Omit<ToastMessage, 'id'>) => {
    const id = `toast-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    setToasts((prev) => [...prev.slice(-3), { ...toast, id }]);
    window.setTimeout(() => {
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, 4500);
  }, []);

  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  useEffect(() => {
    apiClient.updateEndpoints(settings.apiBaseUrl, settings.wsBaseUrl);
  }, [settings.apiBaseUrl, settings.wsBaseUrl]);

  const pruneTerminatedInspections = useCallback((list: BrowserSession[]) => {
    const statusById = new Map(list.map((s) => [s.id, s.status]));
    setInspectedDomBySession((prev) => {
      let changed = false;
      const next: Record<string, BrowserSessionDomSummary> = {};
      for (const [sid, summary] of Object.entries(prev)) {
        const st = statusById.get(sid);
        if (st && st !== 'terminated') {
          next[sid] = summary;
        } else {
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, []);

  const refreshGmailStatus = useCallback(async () => {
    try {
      const st = await apiClient.getGmailStatus();
      setGmailStatus(st);
    } catch {
      // keep existing status when offline
    }
  }, []);

  const connectGmail = useCallback(async () => {
    setGmailBusy(true);
    try {
      const res = await apiClient.connectGmail();
      window.location.href = res.authUrl;
    } catch (err) {
      pushToast({
        title: 'Gmail OAuth Not Ready',
        description: extractErrorMessage(err, 'Unable to start Google OAuth 2.0 flow'),
        tone: 'amber',
      });
    } finally {
      setGmailBusy(false);
    }
  }, [pushToast]);

  const disconnectGmail = useCallback(async () => {
    setGmailBusy(true);
    try {
      const st = await apiClient.disconnectGmail();
      setGmailStatus(st);
      pushToast({ title: 'Gmail Disconnected', tone: 'neutral' });
    } catch (err) {
      pushToast({
        title: 'Disconnect Failed',
        description: extractErrorMessage(err, 'Unable to disconnect Gmail'),
        tone: 'rose',
      });
    } finally {
      setGmailBusy(false);
    }
  }, [pushToast]);

  useEffect(() => {
    void refreshGmailStatus();
    const params = new URLSearchParams(window.location.search);
    const gmailParam = params.get('gmail');
    if (gmailParam === 'connected') {
      const email = params.get('email');
      pushToast({
        title: 'Gmail Connected',
        description: email ? `Authorized as ${email}` : 'Google OAuth 2.0 connected.',
        tone: 'emerald',
      });
      void refreshGmailStatus();
      window.history.replaceState({}, '', window.location.pathname);
    } else if (gmailParam === 'error') {
      pushToast({
        title: 'Gmail Connection Failed',
        description: params.get('reason') ?? 'Google OAuth authorization failed.',
        tone: 'rose',
      });
      window.history.replaceState({}, '', window.location.pathname);
    }
  }, [pushToast, refreshGmailStatus]);

  const refreshGeneratedFiles = useCallback(async () => {
    setGeneratedFilesLoading(true);
    setGeneratedFilesError(null);
    try {
      const files = await apiClient.listGeneratedFiles();
      setGeneratedFiles(files);
    } catch (err) {
      if (!apiClient.getAuthToken()) {
        // Production Supabase requires sign-in (401); keep empty without error banner
        setGeneratedFiles([]);
        setGeneratedFilesError(null);
      } else {
        setGeneratedFilesError(extractErrorMessage(err, 'Unable to load generated files'));
      }
    } finally {
      setGeneratedFilesLoading(false);
    }
  }, []);

  const refreshAuthSession = useCallback(async () => {
    if (!apiClient.getAuthToken()) {
      setAuthUser(null);
      await refreshGeneratedFiles();
      return;
    }
    setAuthLoading(true);
    try {
      const me = await apiClient.getMe();
      setAuthUser(me);
      await refreshGeneratedFiles();
    } catch {
      apiClient.logout();
      setAuthUser(null);
      setGeneratedFiles([]);
    } finally {
      setAuthLoading(false);
    }
  }, [refreshGeneratedFiles]);

  const loginUser = useCallback(
    async (email: string, password: string): Promise<boolean> => {
      setAuthLoading(true);
      try {
        const res = await apiClient.login({ email, password });
        setAuthUser(res.user);
        await refreshGeneratedFiles();
        pushToast({
          title: 'Signed In',
          description: `Authenticated as ${res.user.email}`,
          tone: 'emerald',
        });
        return true;
      } catch (err) {
        pushToast({
          title: 'Sign In Failed',
          description: extractErrorMessage(err, 'Invalid credentials'),
          tone: 'rose',
        });
        return false;
      } finally {
        setAuthLoading(false);
      }
    },
    [pushToast, refreshGeneratedFiles]
  );

  const registerUser = useCallback(
    async (email: string, password: string, displayName?: string): Promise<boolean> => {
      setAuthLoading(true);
      try {
        const res = await apiClient.register({
          email,
          password,
          display_name: displayName,
        });
        setAuthUser(res.user);
        await refreshGeneratedFiles();
        pushToast({
          title: 'Account Created',
          description: `Signed in as ${res.user.email}`,
          tone: 'emerald',
        });
        return true;
      } catch (err) {
        pushToast({
          title: 'Registration Failed',
          description: extractErrorMessage(err, 'Unable to create account'),
          tone: 'rose',
        });
        return false;
      } finally {
        setAuthLoading(false);
      }
    },
    [pushToast, refreshGeneratedFiles]
  );

  const logoutUser = useCallback(() => {
    apiClient.logout();
    setAuthUser(null);
    setGeneratedFiles([]);
    setGeneratedFilesError(null);
    pushToast({ title: 'Signed Out', tone: 'neutral' });
  }, [pushToast]);

  const downloadGeneratedFile = useCallback(
    async (fileId: string, filename: string) => {
      try {
        await apiClient.downloadGeneratedFile(fileId, filename);
      } catch (err) {
        pushToast({
          title: 'Download Failed',
          description: extractErrorMessage(err, 'Unable to download generated file'),
          tone: 'rose',
        });
      }
    },
    [pushToast]
  );

  const deleteGeneratedFile = useCallback(
    async (fileId: string) => {
      try {
        await apiClient.deleteGeneratedFile(fileId);
        setGeneratedFiles((prev) => prev.filter((f) => f.id !== fileId));
        pushToast({ title: 'File Deleted', tone: 'neutral' });
      } catch (err) {
        pushToast({
          title: 'Delete Failed',
          description: extractErrorMessage(err, 'Unable to delete generated file'),
          tone: 'rose',
        });
      }
    },
    [pushToast]
  );

  const refreshExtensionStatus = useCallback(async () => {
    try {
      const ext = await apiClient.getExtensionStatus();
      if (mountedRef.current) setExtensionStatus(ext);
    } catch {
      // ignore transient status errors
    }
  }, []);

  const startExtensionPairing = useCallback(async (): Promise<ExtensionPairStart | null> => {
    if (systemHealth.status !== 'connected') {
      pushToast({
        title: 'Backend Offline',
        description: 'Connect the FastAPI backend before pairing Chrome Extension.',
        tone: 'amber',
      });
      return null;
    }
    try {
      const res = await apiClient.startExtensionPairing();
      return res;
    } catch (err) {
      pushToast({
        title: 'Pairing Failed',
        description: extractErrorMessage(err, 'Unable to generate pairing code'),
        tone: 'rose',
      });
      return null;
    }
  }, [pushToast, systemHealth.status]);

  const disconnectExtension = useCallback(async () => {
    try {
      const res = await apiClient.disconnectExtension();
      setExtensionStatus(res);
      pushToast({ title: 'Chrome Extension Disconnected', tone: 'neutral' });
    } catch (err) {
      pushToast({
        title: 'Disconnect Failed',
        description: extractErrorMessage(err, 'Unable to disconnect Chrome Extension'),
        tone: 'rose',
      });
    }
  }, [pushToast]);

  const refreshData = useCallback(async () => {
    void apiClient
      .getExtensionStatus()
      .then((remoteExt) => {
        if (mountedRef.current) setExtensionStatus(remoteExt);
      })
      .catch(() => null);
    const [remoteTasks, remoteWorkflows, remoteSessions] = await Promise.all([
      apiClient.listTasks().catch(() => null),
      apiClient.listWorkflows().catch(() => null),
      apiClient.listSessions().catch(() => null),
    ]);
    if (remoteTasks !== null) setTasks(remoteTasks);
    if (remoteWorkflows !== null) {
      setWorkflows(remoteWorkflows);
    }
    if (remoteSessions !== null) {
      setSessions(remoteSessions);
      pruneTerminatedInspections(remoteSessions);
    }
  }, [pruneTerminatedInspections]);

  const refreshConnection = useCallback(async (): Promise<SystemHealth> => {
    if (connectionPromiseRef.current) {
      return connectionPromiseRef.current;
    }

    const runCheck = async (): Promise<SystemHealth> => {
      setSystemHealth((prev) => ({ ...prev, status: 'connecting' }));
      const retryDelaysMs = [2000, 4000];
      let health = await apiClient.checkHealth();

      for (const delayMs of retryDelaysMs) {
        if (health.status === 'connected' || !mountedRef.current) {
          break;
        }
        await new Promise((resolve) => window.setTimeout(resolve, delayMs));
        if (!mountedRef.current) {
          break;
        }
        health = await apiClient.checkHealth();
      }

      if (!mountedRef.current) {
        return health;
      }

      setSystemHealth(health);
      if (health.status === 'connected') {
        await refreshData();
        await refreshAuthSession();
      } else {
        // Only show preview session placeholder when offline and no real sessions exist
        setSessions((prev) => (prev.some((s) => !s.isPreview) ? prev : [UI_PREVIEW_SESSION]));
      }
      return health;
    };

    const promise = runCheck().finally(() => {
      connectionPromiseRef.current = null;
    });
    connectionPromiseRef.current = promise;
    return promise;
  }, [refreshData]);

  useEffect(() => {
    mountedRef.current = true;
    void refreshConnection();
    return () => {
      mountedRef.current = false;
      previewTimersRef.current.forEach((id) => window.clearTimeout(id));
    };
  }, [refreshConnection]);

  // Poll backend for live status updates while any real task is active
  const hasActiveBackendTask = useMemo(
    () =>
      systemHealth.status === 'connected' &&
      tasks.some(
        (t) =>
          !t.isPreview &&
          (t.status === 'queued' || t.status === 'planning' || t.status === 'running')
      ),
    [systemHealth.status, tasks]
  );

  useEffect(() => {
    if (!hasActiveBackendTask) return;
    const interval = window.setInterval(() => {
      if (pollInFlightRef.current) return;
      pollInFlightRef.current = true;
      void apiClient
        .listTasks()
        .then((remoteTasks) => {
          if (mountedRef.current) {
            setTasks(remoteTasks);
          }
        })
        .catch(() => {
          // ignore transient poll errors; next tick will retry
        })
        .finally(() => {
          pollInFlightRef.current = false;
        });
    }, 4000);
    return () => window.clearInterval(interval);
  }, [hasActiveBackendTask]);

  const updateSettings = useCallback(
    (patch: Partial<AppSettings>) => {
      setSettings((prev) => {
        const next = { ...prev, ...patch };
        try {
          localStorage.setItem(SETTINGS_STORAGE_KEY, JSON.stringify(next));
        } catch {
          // ignore storage quota errors
        }
        return next;
      });
      if (patch.defaultMode) {
        setExecutionMode(patch.defaultMode);
      }
      pushToast({
        title: 'Settings saved',
        description: 'Operator preferences updated.',
        tone: 'emerald',
      });
    },
    [pushToast]
  );

  const runPreviewSimulation = useCallback(
    (prompt: string, mode: ExecutionMode) => {
      const taskId = `preview-${Date.now()}`;
      const steps = buildPreviewSteps(prompt);
      const verifications = buildPreviewVerifications();
      const startedAt = new Date().toISOString();

      const initialTask: TaskRun = {
        id: taskId,
        prompt,
        mode,
        status: 'running',
        createdAt: startedAt,
        startedAt,
        sessionId: UI_PREVIEW_SESSION.id,
        steps: steps.map((s, idx) => (idx === 0 ? { ...s, status: 'running' } : s)),
        verifications,
        isPreview: true,
      };

      setTasks((prev) => [initialTask, ...prev]);
      setActiveTaskId(taskId);
      setSessions((prev) =>
        prev.map((s) =>
          s.id === UI_PREVIEW_SESSION.id
            ? {
                ...s,
                status: 'active',
                currentUrl: '',
                pageTitle: 'Running UI Preview Simulation',
                lastHeartbeat: new Date().toISOString(),
              }
            : s
        )
      );

      pushToast({
        title: 'UI Preview Simulation Started',
        description: 'FastAPI backend is offline — running labelled UI preview only.',
        tone: 'amber',
      });

      steps.forEach((_, stepIndex) => {
        const delay = (stepIndex + 1) * 1150;
        const timer = window.setTimeout(() => {
          setTasks((prev) =>
            prev.map((task) => {
              if (task.id !== taskId || task.status === 'cancelled') return task;

              const updatedSteps = task.steps.map((step, idx) => {
                if (idx < stepIndex + 1) {
                  return {
                    ...step,
                    status: 'completed' as const,
                    durationMs: 420 + idx * 130,
                  };
                }
                if (idx === stepIndex + 1) {
                  return { ...step, status: 'running' as const };
                }
                return step;
              });

              const isFinished = stepIndex === steps.length - 1;
              const updatedVerifications = isFinished
                ? task.verifications.map((v) => ({ ...v, status: 'passed' as const }))
                : task.verifications.map((v, vIdx) =>
                    vIdx <= Math.floor(stepIndex / 2)
                      ? { ...v, status: 'passed' as const }
                      : v
                  );

              return {
                ...task,
                status: isFinished ? 'completed' : 'running',
                completedAt: isFinished ? new Date().toISOString() : undefined,
                durationMs: isFinished ? delay : undefined,
                steps: updatedSteps,
                verifications: updatedVerifications,
              };
            })
          );

          if (stepIndex === steps.length - 1) {
            setSessions((prev) =>
              prev.map((s) =>
                s.id === UI_PREVIEW_SESSION.id
                  ? {
                      ...s,
                      status: 'idle',
                      currentUrl: '',
                      pageTitle: 'Preview Simulation Complete',
                      lastHeartbeat: new Date().toISOString(),
                    }
                  : s
              )
            );
          }
        }, delay);

        previewTimersRef.current.push(timer);
      });
    },
    [pushToast]
  );

  const planTask = useCallback(
    async (taskId: string) => {
      setTaskBusy(taskId, true);
      try {
        const updated = await apiClient.planTask(taskId);
        upsertTask(updated);
        if (updated.status === 'failed') {
          pushToast({
            title: 'AI Planning Failed',
            description: updated.errorMessage ?? 'Unable to generate execution plan.',
            tone: 'rose',
          });
        } else {
          pushToast({
            title: 'Execution Plan Ready',
            description: `Generated ${updated.steps.length} step(s) via ${updated.plan?.provider ?? 'AI'}.`,
            tone: 'emerald',
          });
        }
      } catch (err) {
        pushToast({
          title: 'Planning Failed',
          description: extractErrorMessage(err, 'Unable to plan task'),
          tone: 'rose',
        });
      } finally {
        setTaskBusy(taskId, false);
      }
    },
    [pushToast, setTaskBusy, upsertTask]
  );

  const runTask = useCallback(
    async (taskId: string) => {
      setTaskBusy(taskId, true);
      // Mark running in UI while awaiting backend confirmation (never completed)
      setTasks((prev) =>
        prev.map((t) => (t.id === taskId ? { ...t, status: 'running' } : t))
      );
      try {
        const updated = await apiClient.runTask(taskId);
        upsertTask(updated);
        await refreshData();

        if (updated.status === 'completed' || updated.status === 'failed') {
          void refreshGeneratedFiles();
        }
        if (updated.status === 'completed') {
          pushToast({
            title: 'Task Completed',
            description: `Executed ${updated.steps.length} step(s) successfully.`,
            tone: 'emerald',
          });
        } else if (updated.status === 'paused') {
          pushToast({
            title: 'User Input Required',
            description:
              'Missing required form answers. Go to Task Centre to fill the missing answers and resume this task.',
            tone: 'amber',
          });
        } else if (updated.status === 'awaiting_approval') {
          pushToast({
            title: 'Human Approval Required',
            description:
              updated.errorMessage ??
              `Step ${updated.pendingApprovalStep ?? ''} requires operator approval.`,
            tone: 'amber',
          });
        } else if (updated.status === 'login_required') {
          pushToast({
            title: 'Login Required',
            description:
              updated.errorMessage ??
              'Website authentication is required. Complete login in the browser preview to resume.',
            tone: 'amber',
          });
        } else if (updated.status === 'failed') {
          pushToast({
            title: 'Task Execution Failed',
            description: updated.errorMessage ?? 'Browser execution stopped on error.',
            tone: 'rose',
          });
        }
      } catch (err) {
        await refreshData();
        pushToast({
          title: 'Execution Request Failed',
          description: extractErrorMessage(err, 'Backend execution failed'),
          tone: 'rose',
        });
      } finally {
        setTaskBusy(taskId, false);
      }
    },
    [pushToast, refreshData, setTaskBusy, upsertTask]
  );

  const startTask = useCallback(
    async (prompt: string, mode?: ExecutionMode) => {
      const trimmed = prompt.trim();
      if (!trimmed) return;
      const chosenMode = mode ?? executionMode;

      let isConnected = systemHealth.status === 'connected';
      if (!isConnected) {
        const recovered = await refreshConnection();
        isConnected = recovered.status === 'connected';
      }

      if (isConnected) {
        try {
          const created = await apiClient.createTask({
            prompt: trimmed,
            mode: chosenMode,
            headless: settings.headlessBrowser,
            max_steps: settings.maxStepsPerTask,
            strict_verification: settings.strictVerification,
            browser_engine: chosenMode === 'autonomous' ? browserEngine : 'playwright',
          });
          upsertTask(created);
          setActiveTaskId(created.id);
          setCommandDraft('');
          if (created.status === 'paused') {
            pushToast({
              title: 'Task Selection Required',
              description:
                created.errorMessage || 'Please select a previous task to continue.',
              tone: 'amber',
            });
            return;
          }
          pushToast({
            title: 'Task Queued',
            description: `Run ${created.id} accepted; starting autonomous pipeline…`,
            tone: 'emerald',
          });
          await runTask(created.id);
          return;
        } catch (err) {
          pushToast({
            title: 'Backend Dispatch Failed',
            description: extractErrorMessage(err, 'Unable to reach /api/tasks'),
            tone: 'rose',
          });
          return;
        }
      }

      if (!settings.allowPreviewSimulation) {
        pushToast({
          title: 'FastAPI Backend Disconnected',
          description: 'Connect the backend or enable UI Preview Simulation in Settings.',
          tone: 'rose',
        });
        return;
      }

      setCommandDraft('');
      runPreviewSimulation(trimmed, chosenMode);
    },
    [
      browserEngine,
      executionMode,
      pushToast,
      refreshConnection,
      runPreviewSimulation,
      runTask,
      settings.allowPreviewSimulation,
      settings.headlessBrowser,
      settings.maxStepsPerTask,
      settings.strictVerification,
      systemHealth.status,
      upsertTask,
    ]
  );

  const approveTask = useCallback(
    async (taskId: string, approve: boolean, stepNumber?: number) => {
      setTaskBusy(taskId, true);
      try {
        const updated = await apiClient.approveTask(taskId, approve, stepNumber);
        upsertTask(updated);
        await refreshData();
        pushToast({
          title: approve ? 'Step Approved & Resumed' : 'Step Rejected · Task Cancelled',
          description: updated.errorMessage ?? `Task status: ${updated.status}`,
          tone: approve
            ? updated.status === 'completed'
              ? 'emerald'
              : updated.status === 'failed'
              ? 'rose'
              : 'amber'
            : 'neutral',
        });
      } catch (err) {
        pushToast({
          title: 'Approval Action Failed',
          description: extractErrorMessage(err, 'Backend approval error'),
          tone: 'rose',
        });
      } finally {
        setTaskBusy(taskId, false);
      }
    },
    [pushToast, refreshData, setTaskBusy, upsertTask]
  );

  const submitTaskAnswers = useCallback(
    async (taskId: string, answers: Record<string, string | string[]>) => {
      setTaskBusy(taskId, true);
      try {
        const updated = await apiClient.submitTaskAnswers(taskId, answers);
        upsertTask(updated);
        await refreshData();
        pushToast({
          title:
            updated.status === 'awaiting_approval'
              ? 'Answers Verified · Approval Required'
              : updated.status === 'paused'
              ? 'Additional Answers Required'
              : 'Answers Submitted',
          description: updated.errorMessage ?? `Task status: ${updated.status}`,
          tone:
            updated.status === 'awaiting_approval'
              ? 'emerald'
              : updated.status === 'failed'
              ? 'rose'
              : 'amber',
        });
      } catch (err) {
        pushToast({
          title: 'Failed to Submit Answers',
          description: extractErrorMessage(err, 'Could not submit form answers'),
          tone: 'rose',
        });
      } finally {
        setTaskBusy(taskId, false);
      }
    },
    [pushToast, refreshData, setTaskBusy, upsertTask]
  );

  const replayTask = useCallback(
    async (taskId: string): Promise<TaskReplayResult | null> => {
      if (systemHealth.status !== 'connected') {
        pushToast({
          title: 'Backend Offline',
          description: 'Connect FastAPI to replay a stored execution plan.',
          tone: 'amber',
        });
        return null;
      }

      setTaskBusy(taskId, true);
      try {
        const res = await apiClient.replayTask(taskId);
        upsertTask(res.task);
        setActiveTaskId(res.replayTaskId);
        pushToast({
          title:
            res.status === 'completed'
              ? 'Plan Replay Completed'
              : res.status === 'awaiting_approval'
              ? 'Replay Awaiting Approval'
              : res.status === 'failed'
              ? 'Plan Replay Failed'
              : 'Plan Replay Started',
          description: `Replay task ${res.replayTaskId} created from ${res.parentTaskId}`,
          tone:
            res.status === 'completed'
              ? 'emerald'
              : res.status === 'failed'
              ? 'rose'
              : 'amber',
        });
        return res;
      } catch (err) {
        pushToast({
          title: 'Replay Failed',
          description: extractErrorMessage(err, 'Unable to replay stored execution plan'),
          tone: 'rose',
        });
        return null;
      } finally {
        setTaskBusy(taskId, false);
      }
    },
    [pushToast, setTaskBusy, systemHealth.status, upsertTask]
  );

  const replayTaskStep = useCallback(
    async (taskId: string, stepNumber: number): Promise<TaskReplayResult | null> => {
      if (systemHealth.status !== 'connected') {
        pushToast({
          title: 'Backend Offline',
          description: 'Connect FastAPI to replay a task from a specific step.',
          tone: 'amber',
        });
        return null;
      }

      setTaskBusy(taskId, true);
      try {
        const res = await apiClient.replayTaskStep(taskId, stepNumber);
        upsertTask(res.task);
        setActiveTaskId(res.replayTaskId);
        pushToast({
          title:
            res.status === 'completed'
              ? `Step ${stepNumber} Replay Completed`
              : res.status === 'awaiting_approval'
              ? `Step ${stepNumber} Replay Awaiting Approval`
              : res.status === 'failed'
              ? `Step ${stepNumber} Replay Failed`
              : `Step ${stepNumber} Replay Started`,
          description: `Replay task ${res.replayTaskId} created from ${res.parentTaskId}`,
          tone:
            res.status === 'completed'
              ? 'emerald'
              : res.status === 'failed'
              ? 'rose'
              : 'amber',
        });
        return res;
      } catch (err) {
        pushToast({
          title: 'Step Replay Failed',
          description: extractErrorMessage(err, `Unable to replay from step ${stepNumber}`),
          tone: 'rose',
        });
        return null;
      } finally {
        setTaskBusy(taskId, false);
      }
    },
    [pushToast, setTaskBusy, systemHealth.status, upsertTask]
  );

  const continueTask = useCallback(
    async (taskId: string, command: string): Promise<TaskContinueResult | null> => {
      if (systemHealth.status !== 'connected') {
        pushToast({
          title: 'FastAPI Backend Disconnected',
          description: 'Connect the FastAPI backend to continue a previous task.',
          tone: 'rose',
        });
        return null;
      }

      setTaskBusy(taskId, true);
      try {
        const res = await apiClient.continueTask(taskId, command);
        upsertTask(res.task);
        setActiveTaskId(res.continuationTaskId);
        await refreshData();
        pushToast({
          title:
            res.status === 'completed'
              ? 'Task Continuation Completed'
              : res.status === 'partial_success'
              ? 'Task Continuation Partial Success'
              : res.status === 'paused'
              ? 'Continuation Needs Input'
              : res.status === 'failed'
              ? 'Task Continuation Failed'
              : 'Task Continuation Started',
          description: `Task ${res.continuationTaskId} created from ${res.parentTaskId} (${res.routingMode})`,
          tone:
            res.status === 'completed'
              ? 'emerald'
              : res.status === 'failed'
              ? 'rose'
              : 'amber',
        });
        return res;
      } catch (err) {
        pushToast({
          title: 'Task Continuation Failed',
          description: extractErrorMessage(err, 'Unable to continue previous task'),
          tone: 'rose',
        });
        return null;
      } finally {
        setTaskBusy(taskId, false);
      }
    },
    [pushToast, refreshData, setTaskBusy, systemHealth.status, upsertTask]
  );

  const checkTaskAuthStatus = useCallback(
    async (taskId: string): Promise<TaskAuthResumeResult | null> => {
      if (systemHealth.status !== 'connected') {
        return null;
      }
      try {
        const res = await apiClient.checkTaskAuthStatus(taskId);
        upsertTask(res.task);
        if (res.resumed) {
          await refreshData();
          pushToast({
            title: 'Login Verified — Task Resumed',
            description: res.message || 'Authentication completed and task execution resumed.',
            tone: res.task.status === 'failed' ? 'rose' : 'emerald',
          });
        }
        return res;
      } catch (err) {
        pushToast({
          title: 'Auth Check Failed',
          description: extractErrorMessage(err, 'Unable to verify authentication status'),
          tone: 'rose',
        });
        return null;
      }
    },
    [pushToast, refreshData, systemHealth.status, upsertTask]
  );

  const cancelTask = useCallback(
    async (taskId: string) => {
      const target = tasks.find((t) => t.id === taskId);
      if (!target) return;

      if (!target.isPreview && systemHealth.status === 'connected') {
        setTaskBusy(taskId, true);
        try {
          const updated = await apiClient.cancelTask(taskId);
          upsertTask(updated);
          await refreshData();
          pushToast({ title: 'Task Cancelled', tone: 'neutral' });
        } catch (err) {
          pushToast({
            title: 'Cancel Failed',
            description: extractErrorMessage(err, 'Backend error'),
            tone: 'rose',
          });
        } finally {
          setTaskBusy(taskId, false);
        }
        return;
      }

      setTasks((prev) =>
        prev.map((t) =>
          t.id === taskId
            ? {
                ...t,
                status: 'cancelled',
                completedAt: new Date().toISOString(),
                steps: t.steps.map((s) =>
                  s.status === 'running' ? { ...s, status: 'failed', note: 'Cancelled by operator' } : s
                ),
              }
            : t
        )
      );
      pushToast({ title: 'Preview task cancelled', tone: 'neutral' });
    },
    [pushToast, refreshData, setTaskBusy, systemHealth.status, tasks, upsertTask]
  );

  const deleteTask = useCallback(
    async (taskId: string) => {
      const target = tasks.find((t) => t.id === taskId);
      if (!target) return;

      if (!target.isPreview && systemHealth.status === 'connected') {
        setTaskBusy(taskId, true);
        try {
          await apiClient.deleteTask(taskId);
          setTasks((prev) => prev.filter((t) => t.id !== taskId));
          setActiveTaskId((prev) => (prev === taskId ? null : prev));
          await refreshData();
          pushToast({
            title: 'Task Deleted',
            description: `Removed ${taskId} and its history.`,
            tone: 'emerald',
          });
        } catch (err) {
          pushToast({
            title: 'Delete Failed',
            description: extractErrorMessage(err, 'Unable to delete task'),
            tone: 'rose',
          });
          throw err;
        } finally {
          setTaskBusy(taskId, false);
        }
        return;
      }

      setTasks((prev) => prev.filter((t) => t.id !== taskId));
      setActiveTaskId((prev) => (prev === taskId ? null : prev));
      pushToast({ title: 'Preview task removed', tone: 'neutral' });
    },
    [pushToast, refreshData, setTaskBusy, systemHealth.status, tasks]
  );

  const setWorkflowBusy = useCallback((workflowId: string, busy: boolean) => {
    setBusyWorkflowIds((prev) => {
      if (busy) return { ...prev, [workflowId]: true };
      const next = { ...prev };
      delete next[workflowId];
      return next;
    });
  }, []);

  const createWorkflow = useCallback(
    async (input: WorkflowCreateInput): Promise<WorkflowTemplate | null> => {
      if (systemHealth.status !== 'connected') {
        pushToast({
          title: 'Backend Offline',
          description: 'Connect FastAPI to save workflows.',
          tone: 'amber',
        });
        return null;
      }
      try {
        const created = await apiClient.createWorkflow(input);
        setWorkflows((prev) => [created, ...prev]);
        pushToast({
          title: 'Workflow saved',
          description: `${created.name} persisted to library.`,
          tone: 'emerald',
        });
        return created;
      } catch (err) {
        pushToast({
          title: 'Failed to create workflow',
          description: extractErrorMessage(err, 'Unable to save workflow'),
          tone: 'rose',
        });
        return null;
      }
    },
    [pushToast, systemHealth.status]
  );

  const updateWorkflow = useCallback(
    async (
      workflowId: string,
      input: WorkflowUpdateInput
    ): Promise<WorkflowTemplate | null> => {
      if (systemHealth.status !== 'connected') {
        pushToast({
          title: 'Backend Offline',
          description: 'Connect FastAPI to update workflows.',
          tone: 'amber',
        });
        return null;
      }
      setWorkflowBusy(workflowId, true);
      try {
        const updated = await apiClient.updateWorkflow(workflowId, input);
        setWorkflows((prev) => prev.map((w) => (w.id === workflowId ? updated : w)));
        pushToast({
          title: 'Workflow updated',
          description: `${updated.name} changes saved.`,
          tone: 'emerald',
        });
        return updated;
      } catch (err) {
        pushToast({
          title: 'Failed to update workflow',
          description: extractErrorMessage(err, 'Unable to update workflow'),
          tone: 'rose',
        });
        return null;
      } finally {
        setWorkflowBusy(workflowId, false);
      }
    },
    [pushToast, setWorkflowBusy, systemHealth.status]
  );

  const deleteWorkflow = useCallback(
    async (workflowId: string): Promise<boolean> => {
      if (systemHealth.status !== 'connected') {
        pushToast({
          title: 'Backend Offline',
          description: 'Connect FastAPI to delete workflows.',
          tone: 'amber',
        });
        return false;
      }
      setWorkflowBusy(workflowId, true);
      try {
        await apiClient.deleteWorkflow(workflowId);
        setWorkflows((prev) => prev.filter((w) => w.id !== workflowId));
        pushToast({ title: 'Workflow deleted', tone: 'neutral' });
        return true;
      } catch (err) {
        pushToast({
          title: 'Failed to delete workflow',
          description: extractErrorMessage(err, 'Unable to delete workflow'),
          tone: 'rose',
        });
        return false;
      } finally {
        setWorkflowBusy(workflowId, false);
      }
    },
    [pushToast, setWorkflowBusy, systemHealth.status]
  );

  const runWorkflow = useCallback(
    async (
      workflowId: string,
      input: WorkflowRunInput = {}
    ): Promise<WorkflowRunResult | null> => {
      if (systemHealth.status !== 'connected') {
        pushToast({
          title: 'Backend Offline',
          description: 'Connect FastAPI to execute workflows.',
          tone: 'amber',
        });
        return null;
      }
      setWorkflowBusy(workflowId, true);
      try {
        const result = await apiClient.runWorkflow(workflowId, {
          mode: input.mode ?? executionMode,
          headless: input.headless ?? settings.headlessBrowser,
          maxSteps: input.maxSteps ?? settings.maxStepsPerTask,
          strictVerification: input.strictVerification ?? settings.strictVerification,
          parameters: input.parameters ?? {},
          targetUrl: input.targetUrl ?? null,
          autoRun: input.autoRun ?? true,
        });
        upsertTask(result.task);
        setActiveTaskId(result.taskId);
        setWorkflows((prev) =>
          prev.map((w) =>
            w.id === workflowId
              ? { ...w, runCount: result.runCount, lastRunAt: result.lastRunAt }
              : w
          )
        );
        pushToast({
          title:
            result.status === 'completed'
              ? 'Workflow completed'
              : result.status === 'awaiting_approval'
              ? 'Approval required'
              : result.status === 'failed'
              ? 'Workflow execution failed'
              : 'Workflow started',
          description: `Task ${result.taskId} (${result.status})`,
          tone:
            result.status === 'completed'
              ? 'emerald'
              : result.status === 'failed'
              ? 'rose'
              : 'amber',
        });
        return result;
      } catch (err) {
        pushToast({
          title: 'Workflow execution failed',
          description: extractErrorMessage(err, 'Unable to run workflow'),
          tone: 'rose',
        });
        return null;
      } finally {
        setWorkflowBusy(workflowId, false);
      }
    },
    [
      browserEngine,
      executionMode,
      pushToast,
      setWorkflowBusy,
      settings.headlessBrowser,
      settings.maxStepsPerTask,
      settings.strictVerification,
      systemHealth.status,
      upsertTask,
    ]
  );

  const saveTaskAsWorkflow = useCallback(
    async (
      taskId: string,
      input: SaveTaskAsWorkflowInput
    ): Promise<WorkflowTemplate | null> => {
      if (systemHealth.status !== 'connected') {
        pushToast({
          title: 'Backend Offline',
          description: 'Connect FastAPI to save tasks as workflows.',
          tone: 'amber',
        });
        return null;
      }
      setTaskBusy(taskId, true);
      try {
        const created = await apiClient.saveTaskAsWorkflow(taskId, input);
        setWorkflows((prev) => [created, ...prev]);
        pushToast({
          title: 'Saved as workflow',
          description: `${created.name} is now available in Workflows.`,
          tone: 'emerald',
        });
        return created;
      } catch (err) {
        pushToast({
          title: 'Failed to save workflow',
          description: extractErrorMessage(err, 'Unable to save task as workflow'),
          tone: 'rose',
        });
        return null;
      } finally {
        setTaskBusy(taskId, false);
      }
    },
    [pushToast, setTaskBusy, systemHealth.status]
  );

  const startSession = useCallback(
    async (label = 'Managed Chromium Session', engine = 'chromium'): Promise<BrowserSession | null> => {
      if (systemHealth.status !== 'connected') {
        pushToast({
          title: 'Backend Offline',
          description: 'Connect FastAPI to launch a real browser session.',
          tone: 'amber',
        });
        return null;
      }
      try {
        const created = await apiClient.startSession(label, settings.headlessBrowser, engine);
        setSessions((prev) => [created, ...prev.filter((s) => !s.isPreview && s.id !== created.id)]);
        pushToast({
          title: 'Browser Session Started',
          description: `${created.label} is active.`,
          tone: 'emerald',
        });
        return created;
      } catch (err) {
        pushToast({
          title: 'Failed to Start Session',
          description: extractErrorMessage(err, 'Playwright session error'),
          tone: 'rose',
        });
        return null;
      }
    },
    [pushToast, settings.headlessBrowser, systemHealth.status]
  );

  const screenshotSession = useCallback(
    async (sessionId: string): Promise<BrowserSessionScreenshot | null> => {
      if (systemHealth.status !== 'connected') return null;
      try {
        const shot = await apiClient.screenshotSession(sessionId);
        pushToast({
          title: 'Screenshot Captured',
          description: shot.pageTitle || shot.currentUrl || sessionId,
          tone: 'emerald',
        });
        return shot;
      } catch (err) {
        pushToast({
          title: 'Screenshot Failed',
          description: extractErrorMessage(err, 'Unable to capture screenshot'),
          tone: 'rose',
        });
        return null;
      }
    },
    [pushToast, systemHealth.status]
  );

  const refreshSessions = useCallback(async () => {
    try {
      const remote = await apiClient.listSessions();
      setSessions(remote);
      pruneTerminatedInspections(remote);
    } catch (err) {
      pushToast({
        title: 'Refresh Sessions Failed',
        description: extractErrorMessage(err, 'Unable to load browser sessions'),
        tone: 'rose',
      });
    }
  }, [pruneTerminatedInspections, pushToast]);

  const inspectSession = useCallback(
    async (sessionId: string): Promise<BrowserSession | null> => {
      if (systemHealth.status !== 'connected') return null;
      try {
        const updated = await apiClient.inspectSession(sessionId);
        setSessions((prev) => prev.map((s) => (s.id === sessionId ? updated : s)));
        if (updated.status === 'terminated') {
          setInspectedDomBySession((prev) => {
            if (!(sessionId in prev)) return prev;
            const next = { ...prev };
            delete next[sessionId];
            return next;
          });
        } else if (updated.domSummary) {
          setInspectedDomBySession((prev) => ({
            ...prev,
            [sessionId]: updated.domSummary!,
          }));
        }
        return updated;
      } catch (err) {
        pushToast({
          title: 'Session Inspect Failed',
          description: extractErrorMessage(err, 'Unable to inspect session'),
          tone: 'rose',
        });
        throw err;
      }
    },
    [pushToast, systemHealth.status]
  );

  const navigateSession = useCallback(
    async (sessionId: string, url: string): Promise<BrowserSession | null> => {
      if (systemHealth.status !== 'connected') return null;
      try {
        const updated = await apiClient.navigateSession(sessionId, url);
        setSessions((prev) => prev.map((s) => (s.id === sessionId ? updated : s)));
        return updated;
      } catch (err) {
        pushToast({
          title: 'Navigation Failed',
          description: extractErrorMessage(err, 'Unable to navigate browser session'),
          tone: 'rose',
        });
        await refreshSessions();
        return null;
      }
    },
    [pushToast, refreshSessions, systemHealth.status]
  );

  const refreshSession = useCallback(
    async (sessionId: string): Promise<BrowserSession | null> => {
      if (systemHealth.status !== 'connected') return null;
      try {
        const updated = await apiClient.refreshSession(sessionId);
        setSessions((prev) => prev.map((s) => (s.id === sessionId ? updated : s)));
        return updated;
      } catch (err) {
        pushToast({
          title: 'Page Refresh Failed',
          description: extractErrorMessage(err, 'Unable to refresh browser page'),
          tone: 'rose',
        });
        await refreshSessions();
        return null;
      }
    },
    [pushToast, refreshSessions, systemHealth.status]
  );

  const interactSession = useCallback(
    async (
      sessionId: string,
      payload: {
        action: 'click' | 'type' | 'key';
        x?: number;
        y?: number;
        text?: string;
        key?: string;
      }
    ): Promise<BrowserSessionScreenshot | null> => {
      if (systemHealth.status !== 'connected') return null;
      try {
        return await apiClient.interactSession(sessionId, payload);
      } catch (err) {
        pushToast({
          title: 'Browser Interaction Failed',
          description: extractErrorMessage(err, 'Unable to interact with browser session'),
          tone: 'rose',
        });
        return null;
      }
    },
    [pushToast, systemHealth.status]
  );

  const stopSession = useCallback(
    async (sessionId: string) => {
      const target = sessions.find((s) => s.id === sessionId);
      if (!target) return;

      if (!target.isPreview && systemHealth.status === 'connected') {
        try {
          const updated = await apiClient.stopSession(sessionId);
          setSessions((prev) => prev.map((s) => (s.id === sessionId ? updated : s)));
          setInspectedDomBySession((prev) => {
            if (!(sessionId in prev)) return prev;
            const next = { ...prev };
            delete next[sessionId];
            return next;
          });
          pushToast({ title: 'Browser Session Stopped', tone: 'neutral' });
          return;
        } catch (err) {
          pushToast({
            title: 'Stop Session Failed',
            description: extractErrorMessage(err, 'Backend error'),
            tone: 'rose',
          });
          return;
        }
      }

      setSessions((prev) =>
        prev.map((s) => (s.id === sessionId ? { ...s, status: 'terminated' } : s))
      );
    },
    [pushToast, sessions, systemHealth.status]
  );

  const controlSession = useCallback(
    async (
      sessionId: string,
      action: 'pause' | 'resume' | 'terminate' | 'screenshot'
    ) => {
      if (action === 'terminate') {
        await stopSession(sessionId);
        return;
      }
      await inspectSession(sessionId);
    },
    [inspectSession, stopSession]
  );

  const activeTask = useMemo(
    () => tasks.find((t) => t.id === activeTaskId) ?? tasks[0] ?? null,
    [activeTaskId, tasks]
  );

  const value = useMemo<OperatorContextValue>(
    () => ({
      activeSection,
      setActiveSection,
      commandDraft,
      setCommandDraft,
      executionMode,
      setExecutionMode,
      browserEngine,
      setBrowserEngine,
      systemHealth,
      refreshConnection,
      refreshData,
      tasks,
      busyTaskIds,
      activeTaskId,
      setActiveTaskId,
      activeTask,
      startTask,
      planTask,
      runTask,
      replayTask,
      replayTaskStep,
      continueTask,
      approveTask,
      checkTaskAuthStatus,
      submitTaskAnswers,
      cancelTask,
      deleteTask,
      workflows,
      busyWorkflowIds,
      createWorkflow,
      updateWorkflow,
      deleteWorkflow,
      runWorkflow,
      saveTaskAsWorkflow,
      sessions,
      inspectedDomBySession,
      startSession,
      inspectSession,
      navigateSession,
      refreshSession,
      screenshotSession,
      interactSession,
      refreshSessions,
      stopSession,
      controlSession,
      settings,
      updateSettings,
      settingsOpen,
      setSettingsOpen,
      toasts,
      dismissToast,
      pushToast,
      gmailStatus,
      gmailBusy,
      refreshGmailStatus,
      connectGmail,
      disconnectGmail,
      extensionStatus,
      refreshExtensionStatus,
      startExtensionPairing,
      disconnectExtension,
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
    }),
    [
      activeSection,
      authLoading,
      authUser,
      commandDraft,
      deleteGeneratedFile,
      downloadGeneratedFile,
      generatedFiles,
      generatedFilesError,
      generatedFilesLoading,
      loginUser,
      logoutUser,
      refreshGeneratedFiles,
      registerUser,
      extensionStatus,
      refreshExtensionStatus,
      startExtensionPairing,
      disconnectExtension,
      executionMode,
      browserEngine,
      systemHealth,
      refreshConnection,
      refreshData,
      tasks,
      busyTaskIds,
      activeTaskId,
      activeTask,
      startTask,
      planTask,
      runTask,
      replayTask,
      replayTaskStep,
      continueTask,
      approveTask,
      checkTaskAuthStatus,
      submitTaskAnswers,
      cancelTask,
      deleteTask,
      workflows,
      busyWorkflowIds,
      createWorkflow,
      updateWorkflow,
      deleteWorkflow,
      runWorkflow,
      saveTaskAsWorkflow,
      sessions,
      inspectedDomBySession,
      startSession,
      inspectSession,
      navigateSession,
      refreshSession,
      screenshotSession,
      interactSession,
      refreshSessions,
      stopSession,
      controlSession,
      settings,
      updateSettings,
      settingsOpen,
      toasts,
      dismissToast,
      pushToast,
      gmailStatus,
      gmailBusy,
      refreshGmailStatus,
      connectGmail,
      disconnectGmail,
      extensionStatus,
      refreshExtensionStatus,
      startExtensionPairing,
      disconnectExtension,
    ]
  );

  return <OperatorContext.Provider value={value}>{children}</OperatorContext.Provider>;
}

export function useOperator(): OperatorContextValue {
  const ctx = useContext(OperatorContext);
  if (!ctx) {
    throw new Error('useOperator must be used within OperatorProvider');
  }
  return ctx;
}
