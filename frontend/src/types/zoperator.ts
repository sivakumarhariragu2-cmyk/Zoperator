export type NavSection =
  | 'dashboard'
  | 'task-centre'
  | 'workflows'
  | 'browser-control'
  | 'execution-verification'
  | 'reports-history'
  | 'document-intelligence'
  | 'generated-files';

export interface VoiceLanguageOption {
  code: string;
  label: string;
  nativeLabel: string;
  supportsCodeMix: boolean;
}

export interface VoiceProviderStatus {
  provider: string;
  displayName: string;
  configured: boolean;
  available: boolean;
  model: string;
  description: string;
  reason?: string | null;
}

export interface VoiceStatusResponse {
  ready: boolean;
  activeProvider?: string | null;
  providers: VoiceProviderStatus[];
  supportedLanguages: VoiceLanguageOption[];
  maxAudioBytes: number;
}

export interface VoiceTranscribeResponse {
  transcript: string;
  languageCode: string;
  detectedLanguage?: string | null;
  provider: string;
  model: string;
  durationMs: number;
  confidence?: number | null;
  warnings: string[];
}

export type ConnectionState = 'connected' | 'connecting' | 'disconnected' | 'error';

export type TaskStatus =
  | 'queued'
  | 'planning'
  | 'awaiting_approval'
  | 'login_required'
  | 'running'
  | 'paused'
  | 'completed'
  | 'partial_success'
  | 'failed'
  | 'cancelled';

export type ExecutionMode = 'autonomous' | 'supervised' | 'verify-only' | 'cross_website';

export type BrowserEngineChoice = 'playwright' | 'browser_use' | 'chrome_extension';

export interface ExtensionStatus {
  connected: boolean;
  extensionId?: string | null;
  browserName?: string | null;
  extensionVersion?: string | null;
  activeTabUrl?: string | null;
  activeTabTitle?: string | null;
  lastSeenAt?: string | null;
}

export interface ExtensionPairStart {
  pairingCode: string;
  expiresAt: string;
  ttlSeconds: number;
}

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
  status: 'pending' | 'running' | 'completed' | 'failed' | 'awaiting_approval' | 'login_required';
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
  workflowId?: string | null;
  parentTaskId?: string | null;
  targetUrl?: string;
  browserEngine?: BrowserEngineChoice;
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
  actionType: 'navigate' | 'extract' | 'interact' | 'verify' | 'export' | string;
  instruction: string;
  target?: string | null;
  selector?: string | null;
  value?: string | null;
  requiresApproval?: boolean;
}

export interface WorkflowParameterDef {
  name: string;
  label: string;
  defaultValue?: string | null;
  required?: boolean;
}

export interface WorkflowTemplate {
  id: string;
  name: string;
  description: string;
  category: 'Research' | 'Operations' | 'QA & Monitoring' | 'Data Extraction' | string;
  schedule?: string | null;
  estimatedDuration: string;
  steps: WorkflowStepDef[];
  promptTemplate: string;
  executionMode?: 'ai_plan' | 'replay_steps' | string;
  parameters?: WorkflowParameterDef[];
  sourceTaskId?: string | null;
  runCount?: number;
  lastRunAt?: string | null;
  createdAt?: string;
  updatedAt?: string;
  isPreview?: boolean;
}

export interface WorkflowCreateInput {
  name: string;
  description?: string;
  category?: string;
  schedule?: string | null;
  estimatedDuration?: string;
  promptTemplate: string;
  steps?: WorkflowStepDef[];
  executionMode?: 'ai_plan' | 'replay_steps';
  parameters?: WorkflowParameterDef[];
  sourceTaskId?: string | null;
}

export type WorkflowUpdateInput = Partial<WorkflowCreateInput>;

export interface WorkflowRunInput {
  parameters?: Record<string, string>;
  mode?: ExecutionMode;
  headless?: boolean;
  maxSteps?: number;
  strictVerification?: boolean;
  targetUrl?: string | null;
  autoRun?: boolean;
}

export interface WorkflowRunResult {
  workflowId: string;
  taskId: string;
  status: TaskStatus;
  renderedPrompt: string;
  runCount: number;
  lastRunAt?: string | null;
  task: TaskRun;
}

export interface TaskReplayResult {
  replayTaskId: string;
  parentTaskId: string;
  status: TaskStatus;
  task: TaskRun;
}

export interface TaskContinueResult {
  continuationTaskId: string;
  parentTaskId: string;
  routingMode: string;
  status: TaskStatus;
  task: TaskRun;
}

export interface TaskAuthResumeResult {
  authenticated: boolean;
  resumed: boolean;
  message: string;
  currentUrl?: string | null;
  task: TaskRun;
}

export interface ExecutionLogItem {
  id: string;
  level: string;
  source: string;
  message: string;
  stepNumber?: number | null;
  metadata?: Record<string, unknown> | null;
  createdAt: string;
}

export interface TaskLogsResponse {
  taskId: string;
  limit: number;
  offset: number;
  total: number;
  hasMore: boolean;
  logs: ExecutionLogItem[];
}

export interface CrossWebsiteCompareInput {
  objective: string;
  urls: string[];
  fields?: string[];
  mode?: ExecutionMode;
  headless?: boolean;
  strictVerification?: boolean;
}

export interface NormalizedComparisonRecord {
  websiteUrl: string;
  websiteLabel: string;
  recordUrl?: string | null;
  originalValues: Record<string, unknown>;
  normalizedValues: Record<string, unknown>;
  isDuplicate: boolean;
}

export interface CrossWebsiteSiteResult {
  websiteUrl: string;
  websiteLabel: string;
  status: 'completed' | 'not_found' | 'blocked' | 'failed' | 'awaiting_approval';
  durationMs?: number | null;
  errorMessage?: string | null;
  verificationPassed: boolean;
  verificationDetail: string;
  records: NormalizedComparisonRecord[];
}

export interface MissingFieldEntry {
  websiteUrl: string;
  websiteLabel: string;
  field: string;
}

export interface ConflictingFieldEntry {
  field: string;
  valuesBySite: Record<string, string>;
}

export interface DuplicateRecordEntry {
  websiteUrl: string;
  websiteLabel: string;
  title: string;
  recordUrl?: string | null;
  duplicateOfSite: string;
}

export interface CrossWebsiteComparisonRow {
  field: string;
  values: Record<string, unknown>;
  originals: Record<string, unknown>;
  hasConflict: boolean;
}

export interface LowestPriceSummary {
  websiteLabel: string;
  websiteUrl: string;
  price: string;
  numericPrice: number;
  validPriceCount: number;
  isConfirmedCheapestOverall: boolean;
  label: string;
}

export interface CrossWebsiteComparisonReport {
  taskId: string;
  objective: string;
  outcome: 'success' | 'partial_success' | 'failed';
  urls: string[];
  fields: string[];
  siteResults: CrossWebsiteSiteResult[];
  comparisonRows: CrossWebsiteComparisonRow[];
  missingValues: MissingFieldEntry[];
  conflictingValues: ConflictingFieldEntry[];
  duplicates: DuplicateRecordEntry[];
  lowestPrice?: LowestPriceSummary | null;
  createdAt: string;
}

export interface CrossWebsiteCompareResponse {
  taskId: string;
  status: string;
  report: CrossWebsiteComparisonReport;
  verifications: VerificationCheck[];
}

export interface SaveTaskAsWorkflowInput {
  name: string;
  description?: string;
  category?: string;
  schedule?: string | null;
  estimatedDuration?: string | null;
  executionMode?: 'ai_plan' | 'replay_steps';
}

export interface WorkflowRunHistoryItem {
  taskId: string;
  status: TaskStatus;
  prompt: string;
  mode: ExecutionMode;
  createdAt: string;
  startedAt?: string | null;
  completedAt?: string | null;
  durationMs?: number | null;
  errorMessage?: string | null;
}

export interface WorkflowRunStats {
  totalRuns: number;
  successfulRuns: number;
  failedRuns: number;
  successRate?: number | null;
  lastRunAt?: string | null;
}

export interface WorkflowRunHistoryResponse {
  workflowId: string;
  workflowName: string;
  limit: number;
  offset: number;
  total: number;
  hasMore: boolean;
  stats: WorkflowRunStats;
  runs: WorkflowRunHistoryItem[];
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

export interface DocumentTable {
  name: string;
  pageNumber: number;
  headers: string[];
  rows: (string | number | boolean | null)[][];
}

export interface DocumentPage {
  pageNumber: number;
  title: string;
  text: string;
  headings: string[];
  tables: DocumentTable[];
  ocrUsed: boolean;
}

export interface DocumentContentPayload {
  pages: DocumentPage[];
  headings: string[];
  tables: DocumentTable[];
  ocrUsed: boolean;
  ocrProvider?: string | null;
  warnings: string[];
}

export interface DocumentOCRStatus {
  sarvamConfigured: boolean;
  tesseractAvailable: boolean;
  primaryProvider: 'sarvam' | 'tesseract' | 'none';
  tesseractLanguages: string[];
}

export interface DocumentSummary {
  id: string;
  originalFilename: string;
  fileType: string;
  mimeType?: string | null;
  sizeBytes: number;
  sha256: string;
  pageCount: number;
  status: string;
  errorMessage?: string | null;
  hasEdits: boolean;
  createdAt: string;
  updatedAt: string;
}

export interface DocumentDetail extends DocumentSummary {
  extracted?: DocumentContentPayload | null;
  edited?: DocumentContentPayload | null;
}

export type DocumentAnalysisMode = 'summarize' | 'key_points' | 'explain';

export interface DocumentCitation {
  pageNumber: number;
  excerpt: string;
}

export interface DocumentAnalyzeResponse {
  documentId: string;
  mode: DocumentAnalysisMode;
  summary: string;
  keyPoints: string[];
  citations: DocumentCitation[];
  pagesAnalyzed: number[];
  totalChunks: number;
  chunksUsed: number;
  provider: string;
  model?: string | null;
}

export interface DocumentChatResponse {
  documentId: string;
  question: string;
  answer: string;
  grounded: boolean;
  insufficientContext: boolean;
  citations: DocumentCitation[];
  pagesConsulted: number[];
  totalChunks: number;
  chunksUsed: number;
  provider: string;
  model?: string | null;
}

export interface DocumentDiffItem {
  changeType: 'added' | 'removed' | 'modified';
  location: string;
  before?: string | null;
  after?: string | null;
}

export interface DocumentCompareResponse {
  docIdA: string;
  docIdB: string;
  filenameA: string;
  filenameB: string;
  additionsCount: number;
  removalsCount: number;
  modificationsCount: number;
  diffs: DocumentDiffItem[];
  aiSummary: string;
  keyChanges: string[];
  provider: string;
  model?: string | null;
}

export interface AuthUser {
  id: string;
  email: string;
  displayName?: string | null;
  createdAt: string;
}

export interface AuthTokenResponse {
  accessToken: string;
  tokenType: string;
  user: AuthUser;
}

export interface GeneratedFileItem {
  id: string;
  userId: string;
  taskId?: string | null;
  originalFilename: string;
  fileType: string;
  mimeType: string;
  sizeBytes: number;
  sha256: string;
  storageStatus: string;
  createdAt: string;
}

export interface BrowserEngineInfo {
  engine: string;
  displayName: string;
  available: boolean;
  reason?: string | null;
  executablePath?: string | null;
}

export interface BrowserSessionScreenshot {
  sessionId: string;
  imageBase64: string;
  mimeType: string;
  currentUrl: string;
  pageTitle: string;
  capturedAt: string;
}

export interface CrossBrowserEngineResult {
  engine: string;
  displayName: string;
  status: 'passed' | 'failed' | 'unavailable';
  finalUrl?: string | null;
  pageTitle?: string | null;
  heading?: string | null;
  textSnippet?: string | null;
  linksCount?: number | null;
  durationMs: number;
  verified: boolean;
  error?: string | null;
}

export interface CrossBrowserCheckResponse {
  url: string;
  results: CrossBrowserEngineResult[];
  checkedAt: string;
}
