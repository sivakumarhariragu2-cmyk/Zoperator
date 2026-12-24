export type NavSection =
  | 'dashboard'
  | 'task-centre'
  | 'workflows'
  | 'browser-control'
  | 'execution-verification'
  | 'reports-history';

export type ConnectionState = 'connected' | 'connecting' | 'disconnected' | 'error';

export type TaskStatus =
  | 'queued'
  | 'planning'
  | 'awaiting_approval'
  | 'running'
  | 'paused'
  | 'completed'
  | 'failed'
  | 'cancelled';

export type ExecutionMode = 'autonomous' | 'supervised' | 'verify-only';

export interface VerificationCheck {
  id: string;
  label: string;
  type: 'dom' | 'visual' | 'network' | 'assertion';
  status: 'passed' | 'pending' | 'failed';
  detail: string;
  confidence?: number;
  timestamp: string;
}

export interface ExecutionStep {
  id: string;
  index: number;
  action: string;
  target?: string;
  selector?: string;
  status: 'pending' | 'running' | 'completed' | 'failed' | 'awaiting_approval';
  durationMs?: number;
  timestamp: string;
  note?: string;
}

export interface TaskPlan {
  task_objective: string;
  ordered_steps: Array<{
    step_number: number;
    action_type: string;
    target_description: string;
    expected_outcome: string;
    verification_criteria: string;
    input_value?: string | null;
  }>;
  verification_criteria: string[];
  provider?: string;
  model?: string | null;
}

export type ExtractionRecordType = 'product' | 'article' | 'table' | 'key_value' | 'generic';

export interface StructuredExtractionResult {
  type: ExtractionRecordType;
  records: Array<Record<string, unknown>>;
  totalExtracted: number;
  requestedCount?: number | null;
  warnings: string[];
}

export interface TaskRun {
  id: string;
  prompt: string;
  mode: ExecutionMode;
  status: TaskStatus;
  createdAt: string;
  startedAt?: string;
  completedAt?: string;
  durationMs?: number;
  sessionId?: string;
  targetUrl?: string;
  steps: ExecutionStep[];
  verifications: VerificationCheck[];
  plan?: TaskPlan | null;
  extractedData?: unknown[];
  structuredResults?: StructuredExtractionResult | null;
  pendingApprovalStep?: number | null;
  /** True only when generated locally as a UI preview while backend is offline */
  isPreview?: boolean;
  errorMessage?: string;
}

export interface WorkflowStepDef {
  id: string;
  title: string;
  actionType: 'navigate' | 'extract' | 'interact' | 'verify' | 'export';
  instruction: string;
}

export interface WorkflowTemplate {
  id: string;
  name: string;
  description: string;
  category: 'Research' | 'Operations' | 'QA & Monitoring' | 'Data Extraction';
  schedule?: string;
  estimatedDuration: string;
  steps: WorkflowStepDef[];
  promptTemplate: string;
  isPreview?: boolean;
}

export interface BrowserSessionDomSummary {
  url?: string;
  title?: string;
  headings: number;
  links: number;
  inputs: number;
  buttons: number;
  tables: number;
}

export interface BrowserSession {
  id: string;
  label: string;
  engine: 'Chromium' | 'Playwright-Stealth';
  status: 'active' | 'idle' | 'paused' | 'terminated';
  currentUrl: string;
  pageTitle: string;
  viewport: string;
  latencyMs?: number;
  memoryMb?: number;
  createdAt?: string;
  lastHeartbeat: string;
  domSummary?: BrowserSessionDomSummary | null;
  isPreview?: boolean;
}

export interface SystemHealth {
  status: ConnectionState;
  backendVersion?: string;
  activeWorkers?: number;
  browserPoolAvailable?: number;
  lastCheckedAt: string;
  latencyMs?: number;
  errorDetail?: string;
}

export interface AppSettings {
  apiBaseUrl: string;
  wsBaseUrl: string;
  defaultMode: ExecutionMode;
  headlessBrowser: boolean;
  strictVerification: boolean;
  maxStepsPerTask: number;
  allowPreviewSimulation: boolean;
}

export interface GmailStatus {
  configured: boolean;
  connected: boolean;
  email?: string | null;
  scopes: string[];
  tokenExpired: boolean;
  message?: string | null;
}
