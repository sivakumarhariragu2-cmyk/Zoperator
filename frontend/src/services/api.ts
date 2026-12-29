import type {
  AuthTokenResponse,
  AuthUser,
  BrowserEngineChoice,
  BrowserEngineInfo,
  BrowserSession,
  BrowserSessionScreenshot,
  CrossBrowserCheckResponse,
  CrossWebsiteCompareInput,
  CrossWebsiteCompareResponse,
  DocumentAnalysisMode,
  DocumentAnalyzeResponse,
  DocumentChatResponse,
  DocumentCompareResponse,
  DocumentDetail,
  DocumentOCRStatus,
  DocumentPage,
  DocumentSummary,
  DocumentTable,
  ExecutionMode,
  ExtensionPairStart,
  ExtensionStatus,
  GeneratedFileItem,
  GmailStatus,
  SaveTaskAsWorkflowInput,
  SystemHealth,
  TaskAuthResumeResult,
  TaskContinueResult,
  TaskLogsResponse,
  TaskReplayResult,
  TaskRun,
  VoiceStatusResponse,
  VoiceTranscribeResponse,
  WorkflowCreateInput,
  WorkflowRunHistoryResponse,
  WorkflowRunInput,
  WorkflowRunResult,
  WorkflowTemplate,
  WorkflowUpdateInput,
} from '../types/zoperator';

export interface CreateTaskPayload {
  prompt: string;
  mode: ExecutionMode;
  headless?: boolean;
  max_steps?: number;
  strict_verification?: boolean;
  browser_engine?: BrowserEngineChoice;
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

interface ZOperatorDesktopBridge {
  appName?: string;
  isDesktop?: boolean;
  platform?: string;
  apiBaseUrl?: string;
  wsBaseUrl?: string;
}

export function resolveDefaultEndpoints(): { apiBaseUrl: string; wsBaseUrl: string } {
  const desktopBridge =
    typeof window !== 'undefined'
      ? (window as Window & { zoperatorDesktop?: ZOperatorDesktopBridge }).zoperatorDesktop
      : undefined;

  const apiBaseUrl = (
    desktopBridge?.apiBaseUrl ||
    import.meta.env.VITE_API_BASE_URL ||
    'http://127.0.0.1:8001'
  ).replace(/\/+$/, '');

  const wsBaseUrl = desktopBridge?.apiBaseUrl
    ? (desktopBridge.wsBaseUrl || desktopBridge.apiBaseUrl.replace(/^http/i, 'ws')).replace(
        /\/+$/,
        ''
      )
    : (
        desktopBridge?.wsBaseUrl ||
        import.meta.env.VITE_WS_BASE_URL ||
        apiBaseUrl.replace(/^http/i, 'ws')
      ).replace(/\/+$/, '');

  return { apiBaseUrl, wsBaseUrl };
}

const { apiBaseUrl: ENV_API_BASE_URL, wsBaseUrl: ENV_WS_BASE_URL } =
  resolveDefaultEndpoints();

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

  public getAuthToken(): string | null {
    try {
      return localStorage.getItem('zoperator_auth_token');
    } catch {
      return null;
    }
  }

  public setAuthToken(token: string | null): void {
    try {
      if (token) {
        localStorage.setItem('zoperator_auth_token', token);
      } else {
        localStorage.removeItem('zoperator_auth_token');
      }
    } catch {
      // ignore storage quota errors
    }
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
      const token = this.getAuthToken();
      const baseHeaders: Record<string, string> = {
        ...(options.body !== undefined ? { 'Content-Type': 'application/json' } : {}),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      };
      const response = await fetch(`${this.baseUrl}${path}`, {
        ...options,
        signal: controller.signal,
        headers: {
          ...baseHeaders,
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
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') {
        throw new ApiError(
          `Request timed out after ${Math.round(timeoutMs / 1000)}s`,
          408,
          `Backend did not finish ${options.method ?? 'GET'} ${path} within ${Math.round(timeoutMs / 1000)}s.`
        );
      }
      throw err;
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
      }>('/api/health', { method: 'GET' }, 20000);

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

  public async getTaskLogs(
    taskId: string,
    limit = 50,
    offset = 0
  ): Promise<TaskLogsResponse> {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
    });
    return this.request<TaskLogsResponse>(
      `/api/tasks/${encodeURIComponent(taskId)}/logs?${params.toString()}`
    );
  }

  public async compareCrossWebsite(
    payload: CrossWebsiteCompareInput
  ): Promise<CrossWebsiteCompareResponse> {
    return this.request<CrossWebsiteCompareResponse>(
      '/api/cross-website/compare',
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
      180000
    );
  }

  public async listCrossWebsiteTasks(): Promise<CrossWebsiteCompareResponse[]> {
    return this.request<CrossWebsiteCompareResponse[]>(
      '/api/cross-website/tasks',
      { method: 'GET' },
      20000
    );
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
      120000
    );
  }

  public async replayTask(taskId: string): Promise<TaskReplayResult> {
    return this.request<TaskReplayResult>(
      `/api/tasks/${encodeURIComponent(taskId)}/replay`,
      { method: 'POST' },
      90000
    );
  }

  public async replayTaskStep(
    taskId: string,
    stepNumber: number
  ): Promise<TaskReplayResult> {
    return this.request<TaskReplayResult>(
      `/api/tasks/${encodeURIComponent(taskId)}/steps/${stepNumber}/replay`,
      { method: 'POST' },
      90000
    );
  }

  public async continueTask(
    taskId: string,
    command: string
  ): Promise<TaskContinueResult> {
    return this.request<TaskContinueResult>(
      `/api/tasks/${encodeURIComponent(taskId)}/continue`,
      {
        method: 'POST',
        body: JSON.stringify({ command, auto_run: true }),
      },
      120000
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

  public async checkTaskAuthStatus(taskId: string): Promise<TaskAuthResumeResult> {
    return this.request<TaskAuthResumeResult>(
      `/api/tasks/${encodeURIComponent(taskId)}/auth-status`,
      { method: 'POST' },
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

  public async saveTaskAsWorkflow(
    taskId: string,
    payload: SaveTaskAsWorkflowInput
  ): Promise<WorkflowTemplate> {
    return this.request<WorkflowTemplate>(
      `/api/tasks/${encodeURIComponent(taskId)}/save-workflow`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      }
    );
  }

  public async listWorkflows(): Promise<WorkflowTemplate[]> {
    return this.request<WorkflowTemplate[]>('/api/workflows');
  }

  public async createWorkflow(payload: WorkflowCreateInput): Promise<WorkflowTemplate> {
    return this.request<WorkflowTemplate>('/api/workflows', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
  }

  public async updateWorkflow(
    workflowId: string,
    payload: WorkflowUpdateInput
  ): Promise<WorkflowTemplate> {
    return this.request<WorkflowTemplate>(`/api/workflows/${encodeURIComponent(workflowId)}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
  }

  public async deleteWorkflow(workflowId: string): Promise<void> {
    await this.request<void>(`/api/workflows/${encodeURIComponent(workflowId)}`, {
      method: 'DELETE',
    });
  }

  public async runWorkflow(
    workflowId: string,
    payload: WorkflowRunInput = {}
  ): Promise<WorkflowRunResult> {
    return this.request<WorkflowRunResult>(
      `/api/workflows/${encodeURIComponent(workflowId)}/run`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
      90000
    );
  }

  public async getWorkflowRuns(
    workflowId: string,
    limit = 10,
    offset = 0
  ): Promise<WorkflowRunHistoryResponse> {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
    });
    return this.request<WorkflowRunHistoryResponse>(
      `/api/workflows/${encodeURIComponent(workflowId)}/runs?${params.toString()}`
    );
  }

  public async listSessions(): Promise<BrowserSession[]> {
    return this.request<BrowserSession[]>('/api/sessions', { method: 'GET' }, 20000);
  }

  public async getBrowserEngines(): Promise<BrowserEngineInfo[]> {
    return this.request<BrowserEngineInfo[]>('/api/sessions/engines', { method: 'GET' }, 15000);
  }

  public async runCrossBrowserCheck(payload: {
    url: string;
    engines: string[];
    headless?: boolean;
  }): Promise<CrossBrowserCheckResponse> {
    return this.request<CrossBrowserCheckResponse>(
      '/api/sessions/cross-browser-check',
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
      90000
    );
  }

  public async startSession(
    label = 'Managed Chromium Session',
    headless?: boolean,
    engine = 'chromium'
  ): Promise<BrowserSession> {
    return this.request<BrowserSession>(
      '/api/sessions',
      {
        method: 'POST',
        body: JSON.stringify({ label, headless, engine }),
      },
      25000
    );
  }

  public async inspectSession(sessionId: string): Promise<BrowserSession> {
    return this.request<BrowserSession>(
      `/api/sessions/${encodeURIComponent(sessionId)}`,
      { method: 'GET' },
      20000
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

  public async screenshotSession(sessionId: string): Promise<BrowserSessionScreenshot> {
    return this.request<BrowserSessionScreenshot>(
      `/api/sessions/${encodeURIComponent(sessionId)}/screenshot`,
      { method: 'POST' },
      20000
    );
  }

  public async interactSession(
    sessionId: string,
    payload: {
      action: 'click' | 'type' | 'key';
      x?: number;
      y?: number;
      text?: string;
      key?: string;
    }
  ): Promise<BrowserSessionScreenshot> {
    return this.request<BrowserSessionScreenshot>(
      `/api/sessions/${encodeURIComponent(sessionId)}/interact`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
      20000
    );
  }

  public async stopSession(sessionId: string): Promise<BrowserSession> {
    return this.request<BrowserSession>(
      `/api/sessions/${encodeURIComponent(sessionId)}/stop`,
      { method: 'POST' },
      20000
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

  public async getExtensionStatus(): Promise<ExtensionStatus> {
    return this.request<ExtensionStatus>('/api/extension/status');
  }

  public async startExtensionPairing(): Promise<ExtensionPairStart> {
    return this.request<ExtensionPairStart>('/api/extension/pair/start', {
      method: 'POST',
    });
  }

  public async disconnectExtension(): Promise<ExtensionStatus> {
    return this.request<ExtensionStatus>('/api/extension/disconnect', {
      method: 'POST',
    });
  }

  // Document Intelligence APIs
  public async getDocumentOcrStatus(): Promise<DocumentOCRStatus> {
    return this.request<DocumentOCRStatus>('/api/documents/ocr-status');
  }

  public async uploadDocument(
    file: File,
    ocrLang?: string,
    contentType?: 'mixed' | 'handwritten' | 'printed'
  ): Promise<DocumentDetail> {
    const params = new URLSearchParams();
    if (ocrLang) params.set('ocr_lang', ocrLang);
    if (contentType) params.set('content_type', contentType);
    const qs = params.toString();
    const query = qs ? `?${qs}` : '';
    const timeoutMs = 120000;

    for (let attempt = 0; attempt < 2; attempt += 1) {
      const controller = new AbortController();
      const timer = window.setTimeout(() => controller.abort(), timeoutMs);
      const formData = new FormData();
      formData.append('file', file);

      try {
        // Do NOT set Content-Type manually so browser injects multipart/form-data boundary
        const response = await fetch(`${this.baseUrl}/api/documents/upload${query}`, {
          method: 'POST',
          body: formData,
          signal: controller.signal,
        });
        if (!response.ok) {
          if (attempt === 0 && (response.status === 502 || response.status === 503 || response.status === 504)) {
            await new Promise((resolve) => window.setTimeout(resolve, 2500));
            continue;
          }
          let detail = response.statusText;
          try {
            const body = (await response.json()) as { detail?: string };
            if (body?.detail) detail = body.detail;
          } catch {
            // ignore non-json error body
          }
          throw new ApiError(`Upload failed (${response.status})`, response.status, detail);
        }
        return (await response.json()) as DocumentDetail;
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') {
          throw new ApiError(
            `Upload timed out after ${Math.round(timeoutMs / 1000)}s`,
            408,
            'Document upload or OCR processing took too long. Please retry.'
          );
        }
        if (attempt === 0 && err instanceof TypeError) {
          await new Promise((resolve) => window.setTimeout(resolve, 2500));
          continue;
        }
        throw err;
      } finally {
        window.clearTimeout(timer);
      }
    }

    throw new ApiError('Upload failed', 503, 'Backend temporarily unavailable');
  }

  public async listDocuments(): Promise<DocumentSummary[]> {
    return this.request<DocumentSummary[]>('/api/documents');
  }

  public async getDocument(docId: string): Promise<DocumentDetail> {
    return this.request<DocumentDetail>(`/api/documents/${encodeURIComponent(docId)}`);
  }

  public async editDocument(
    docId: string,
    payload: { pages?: DocumentPage[]; tables?: DocumentTable[] }
  ): Promise<DocumentDetail> {
    return this.request<DocumentDetail>(`/api/documents/${encodeURIComponent(docId)}/edit`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    });
  }

  public async exportDocument(
    docId: string,
    format: 'txt' | 'csv' | 'xlsx' | 'json'
  ): Promise<{ blob: Blob; filename: string }> {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 20000);
    try {
      const response = await fetch(
        `${this.baseUrl}/api/documents/${encodeURIComponent(docId)}/export?format=${encodeURIComponent(format)}`,
        { signal: controller.signal }
      );
      if (!response.ok) {
        let detail = response.statusText;
        try {
          const body = (await response.json()) as { detail?: string };
          if (body?.detail) detail = body.detail;
        } catch {
          // ignore
        }
        throw new ApiError(`Export failed (${response.status})`, response.status, detail);
      }
      const disp = response.headers.get('content-disposition') ?? '';
      const match = /filename="?([^";]+)"?/i.exec(disp);
      const filename = match?.[1] ?? `document_edited.${format}`;
      const blob = await response.blob();
      return { blob, filename };
    } finally {
      window.clearTimeout(timer);
    }
  }

  public async deleteDocument(docId: string): Promise<void> {
    await this.request<void>(`/api/documents/${encodeURIComponent(docId)}`, {
      method: 'DELETE',
    });
  }

  public async analyzeDocument(
    docId: string,
    payload: { mode: DocumentAnalysisMode; use_edited?: boolean; page_numbers?: number[] }
  ): Promise<DocumentAnalyzeResponse> {
    return this.request<DocumentAnalyzeResponse>(
      `/api/documents/${encodeURIComponent(docId)}/analyze`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
      60000
    );
  }

  public async chatWithDocument(
    docId: string,
    payload: {
      question: string;
      use_edited?: boolean;
      page_numbers?: number[];
      history?: Array<{ role: 'user' | 'assistant'; content: string }>;
    }
  ): Promise<DocumentChatResponse> {
    return this.request<DocumentChatResponse>(
      `/api/documents/${encodeURIComponent(docId)}/chat`,
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
      60000
    );
  }

  public async compareDocuments(payload: {
    doc_id_a: string;
    doc_id_b: string;
    use_edited?: boolean;
  }): Promise<DocumentCompareResponse> {
    return this.request<DocumentCompareResponse>(
      '/api/documents/compare',
      {
        method: 'POST',
        body: JSON.stringify(payload),
      },
      60000
    );
  }

  public async register(payload: {
    email: string;
    password: string;
    display_name?: string;
  }): Promise<AuthTokenResponse> {
    const res = await this.request<AuthTokenResponse>('/api/auth/register', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    this.setAuthToken(res.accessToken);
    return res;
  }

  public async login(payload: { email: string; password: string }): Promise<AuthTokenResponse> {
    const res = await this.request<AuthTokenResponse>('/api/auth/login', {
      method: 'POST',
      body: JSON.stringify(payload),
    });
    this.setAuthToken(res.accessToken);
    return res;
  }

  public async getMe(): Promise<AuthUser> {
    return this.request<AuthUser>('/api/auth/me');
  }

  public logout(): void {
    this.setAuthToken(null);
  }

  public async listGeneratedFiles(): Promise<GeneratedFileItem[]> {
    return this.request<GeneratedFileItem[]>('/api/generated-files');
  }

  public async downloadGeneratedFile(fileId: string, filename: string): Promise<void> {
    const token = this.getAuthToken();
    const response = await fetch(
      `${this.baseUrl}/api/generated-files/${encodeURIComponent(fileId)}/download`,
      {
        method: 'GET',
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      }
    );
    if (!response.ok) {
      let detail = response.statusText;
      try {
        const body = (await response.json()) as { detail?: string };
        if (body?.detail) detail = body.detail;
      } catch {
        // ignore non-json error body
      }
      throw new ApiError(`Download failed (${response.status})`, response.status, detail);
    }
    const blob = await response.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = filename || `generated_${fileId}.xlsx`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  }

  public async deleteGeneratedFile(fileId: string): Promise<void> {
    await this.request<void>(`/api/generated-files/${encodeURIComponent(fileId)}`, {
      method: 'DELETE',
    });
  }

  // Z-Voice AI Speech Recognition APIs
  public async getVoiceStatus(): Promise<VoiceStatusResponse> {
    return this.request<VoiceStatusResponse>('/api/voice/status');
  }

  public async transcribeVoice(
    audioBlob: Blob,
    language: string = 'ta-en',
    provider?: string
  ): Promise<VoiceTranscribeResponse> {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 45000);
    try {
      const formData = new FormData();
      const ext = audioBlob.type.includes('wav')
        ? 'wav'
        : audioBlob.type.includes('mp4')
        ? 'm4a'
        : audioBlob.type.includes('ogg')
        ? 'ogg'
        : 'webm';
      formData.append('audio', audioBlob, `zvoice_recording.${ext}`);
      formData.append('language', language);
      if (provider && provider !== 'auto') {
        formData.append('provider', provider);
      }

      const headers = new Headers();
      const token = this.getAuthToken();
      if (token) {
        headers.set('Authorization', `Bearer ${token}`);
      }

      const response = await fetch(`${this.baseUrl}/api/voice/transcribe`, {
        method: 'POST',
        headers,
        body: formData,
        signal: controller.signal,
      });

      if (!response.ok) {
        let detail = '';
        try {
          const errJson = (await response.json()) as { detail?: string };
          detail = errJson.detail || '';
        } catch {
          detail = await response.text().catch(() => '');
        }
        throw new ApiError(
          detail || `Voice transcription failed (${response.status})`,
          response.status,
          detail
        );
      }

      return (await response.json()) as VoiceTranscribeResponse;
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') {
        throw new ApiError(
          'Voice transcription timed out after 45s. Please try again.',
          504,
          'Timeout'
        );
      }
      throw err;
    } finally {
      window.clearTimeout(timer);
    }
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
