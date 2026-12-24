import type {
  BrowserSession,
  ExecutionMode,
  GmailStatus,
  SystemHealth,
  TaskRun,
  WorkflowTemplate,
} from '../types/zoperator';

export interface CreateTaskPayload {
  prompt: string;
  mode: ExecutionMode;
  headless?: boolean;
  max_steps?: number;
  strict_verification?: boolean;
  auto_run?: boolean;
}

export class ApiError extends Error {
  status: number;
  detail?: string;

  constructor(message: string, status: number, detail?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

const ENV_API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8001'
).replace(/\/+$/, '');

const ENV_WS_BASE_URL = (
  import.meta.env.VITE_WS_BASE_URL ||
  ENV_API_BASE_URL.replace(/^http/i, 'ws')
).replace(/\/+$/, '');

/**
 * FastAPI HTTP + WebSocket client for Z-Operator.
 * Maps directly to backend/app/api/routes/*.
 */
export class ZOperatorApiClient {
  private baseUrl: string;
  private wsBaseUrl: string;

  constructor(baseUrl = ENV_API_BASE_URL, wsBaseUrl = ENV_WS_BASE_URL) {
    this.baseUrl = baseUrl.replace(/\/+$/, '');
    this.wsBaseUrl = wsBaseUrl.replace(/\/+$/, '');
  }

  public updateEndpoints(baseUrl: string, wsBaseUrl: string) {
    this.baseUrl = baseUrl.replace(/\/+$/, '');
    this.wsBaseUrl = wsBaseUrl.replace(/\/+$/, '');
  }

  private async request<T>(
    path: string,
    options: RequestInit = {},
    timeoutMs = 8000
  ): Promise<T> {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), timeoutMs);

    try {
      const response = await fetch(`${this.baseUrl}${path}`, {
        ...options,
        signal: controller.signal,
        headers: {
          'Content-Type': 'application/json',
          ...(options.headers ?? {}),
        },
      });

      if (!response.ok) {
        let detail = response.statusText;
        try {
          const body = (await response.json()) as { detail?: string };
          if (body?.detail) detail = body.detail;
        } catch {
          // ignore non-json error body
        }
        throw new ApiError(`Request failed (${response.status})`, response.status, detail);
      }

      if (response.status === 204 || response.status === 205) {
        return undefined as T;
      }
      const text = await response.text();
      if (!text.trim()) {
        return undefined as T;
      }
      return JSON.parse(text) as T;
    } finally {
      window.clearTimeout(timer);
    }
  }

  public async checkHealth(): Promise<SystemHealth> {
    const started = performance.now();
    try {
      const data = await this.request<{
        status: string;
        version?: string;
        active_workers?: number;
        browser_pool_available?: number;
        database?: string;
      }>('/api/health', { method: 'GET' }, 3000);

      return {
        status: data.status === 'ok' ? 'connected' : 'error',
        backendVersion: data.version,
        activeWorkers: data.active_workers,
        browserPoolAvailable: data.browser_pool_available,
        latencyMs: Math.round(performance.now() - started),
        lastCheckedAt: new Date().toISOString(),
      };
    } catch (err) {
      return {
        status: 'disconnected',
        lastCheckedAt: new Date().toISOString(),
        errorDetail: err instanceof Error ? err.message : 'FastAPI backend unreachable',
      };
    }
  }

  public async listTasks(): Promise<TaskRun[]> {
    return this.request<TaskRun[]>('/api/tasks');
  }

  public async getTask(taskId: string): Promise<TaskRun> {
    return this.request<TaskRun>(`/api/tasks/${encodeURIComponent(taskId)}`);
  }

  public async createTask(payload: CreateTaskPayload): Promise<TaskRun> {
    return this.request<TaskRun>(
      '/api/tasks',
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
      payload.auto_run ? 60000 : 10000
    );
  }

  public async planTask(taskId: string): Promise<TaskRun> {
    return this.request<TaskRun>(
      `/api/tasks/${encodeURIComponent(taskId)}/plan`,
      { method: 'POST' },
      45000
    );
  }

  public async runTask(taskId: string): Promise<TaskRun> {
    return this.request<TaskRun>(
      `/api/tasks/${encodeURIComponent(taskId)}/run`,
      { method: 'POST' },
      60000
    );
  }

  public async approveTask(
    taskId: string,
    approve = true,
    stepNumber?: number
  ): Promise<TaskRun> {
    return this.request<TaskRun>(
      `/api/tasks/${encodeURIComponent(taskId)}/approve`,
      {
        method: 'POST',
        body: JSON.stringify({ approve, step_number: stepNumber }),
      },
      60000
    );
  }

  public async submitTaskAnswers(
    taskId: string,
    answers: Record<string, string | string[]>
  ): Promise<TaskRun> {
    return this.request<TaskRun>(
      `/api/tasks/${encodeURIComponent(taskId)}/answers`,
      {
        method: 'POST',
        body: JSON.stringify({ answers }),
      },
      90000
    );
  }

  public async cancelTask(taskId: string): Promise<TaskRun> {
    return this.request<TaskRun>(`/api/tasks/${encodeURIComponent(taskId)}/cancel`, {
      method: 'POST',
    });
  }

  public async deleteTask(taskId: string): Promise<void> {
    await this.request<void>(`/api/tasks/${encodeURIComponent(taskId)}`, {
      method: 'DELETE',
    });
  }

  public async listWorkflows(): Promise<WorkflowTemplate[]> {
    return this.request<WorkflowTemplate[]>('/api/workflows');
  }

  public async listSessions(): Promise<BrowserSession[]> {
    return this.request<BrowserSession[]>('/api/sessions');
  }

  public async startSession(
    label = 'Managed Chromium Session',
    headless?: boolean
  ): Promise<BrowserSession> {
    return this.request<BrowserSession>(
      '/api/sessions',
      {
        method: 'POST',
        body: JSON.stringify({ label, headless }),
      },
      20000
    );
  }

  public async inspectSession(sessionId: string): Promise<BrowserSession> {
    return this.request<BrowserSession>(
      `/api/sessions/${encodeURIComponent(sessionId)}`
    );
  }

  public async navigateSession(sessionId: string, url: string): Promise<BrowserSession> {
    return this.request<BrowserSession>(
      `/api/sessions/${encodeURIComponent(sessionId)}/navigate`,
      {
        method: 'POST',
        body: JSON.stringify({ url }),
      },
      25000
    );
  }

  public async refreshSession(sessionId: string): Promise<BrowserSession> {
    return this.request<BrowserSession>(
      `/api/sessions/${encodeURIComponent(sessionId)}/refresh`,
      { method: 'POST' },
      25000
    );
  }

  public async stopSession(sessionId: string): Promise<BrowserSession> {
    return this.request<BrowserSession>(
      `/api/sessions/${encodeURIComponent(sessionId)}/stop`,
      { method: 'POST' }
    );
  }

  public async controlSession(
    sessionId: string,
    action: 'pause' | 'resume' | 'terminate' | 'screenshot'
  ): Promise<BrowserSession> {
    if (action === 'terminate') {
      return this.stopSession(sessionId);
    }
    return this.inspectSession(sessionId);
  }

  public async getGmailStatus(): Promise<GmailStatus> {
    const raw = await this.request<GmailStatus & { token_expired?: boolean }>(
      '/api/integrations/gmail/status'
    );
    return {
      configured: Boolean(raw.configured),
      connected: Boolean(raw.connected),
      email: raw.email ?? null,
      scopes: Array.isArray(raw.scopes) ? raw.scopes : [],
      tokenExpired: Boolean(raw.tokenExpired ?? raw.token_expired),
      message: raw.message ?? null,
    };
  }

  public async connectGmail(): Promise<{ authUrl: string; state: string }> {
    const raw = await this.request<{ auth_url?: string; authUrl?: string; state: string }>(
      '/api/integrations/gmail/connect',
      { method: 'POST' }
    );
    const authUrl = raw.authUrl ?? raw.auth_url ?? '';
    if (!authUrl) {
      throw new Error('Backend did not return a Google OAuth authorization URL.');
    }
    return { authUrl, state: raw.state };
  }

  public async disconnectGmail(): Promise<GmailStatus> {
    const raw = await this.request<GmailStatus & { token_expired?: boolean }>(
      '/api/integrations/gmail/disconnect',
      { method: 'POST' }
    );
    return {
      configured: Boolean(raw.configured),
      connected: Boolean(raw.connected),
      email: raw.email ?? null,
      scopes: Array.isArray(raw.scopes) ? raw.scopes : [],
      tokenExpired: Boolean(raw.tokenExpired ?? raw.token_expired),
      message: raw.message ?? null,
    };
  }

  public connectTaskStream(
    taskId: string,
    onMessage: (event: MessageEvent) => void,
    onError?: (err: Event) => void
  ): WebSocket {
    const ws = new WebSocket(`${this.wsBaseUrl}/ws/tasks/${encodeURIComponent(taskId)}`);
    ws.onmessage = onMessage;
    if (onError) ws.onerror = onError;
    return ws;
  }
}

export const apiClient = new ZOperatorApiClient();
