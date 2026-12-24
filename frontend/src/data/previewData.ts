import type {
  BrowserSession,
  ExecutionStep,
  VerificationCheck,
  WorkflowTemplate,
} from '../types/zoperator';

export interface SuggestedCommand {
  id: string;
  label: string;
  category: string;
  prompt: string;
  estimatedTime: string;
}

export const SUGGESTED_COMMANDS: SuggestedCommand[] = [
  {
    id: 'cmd-1',
    label: 'Competitive Pricing Audit',
    category: 'Data Extraction',
    prompt:
      'Open the enterprise pricing pages for Linear, Notion, and Vercel, extract tier names, monthly seat prices, and SSO availability, and verify the table against page text.',
    estimatedTime: '~45s',
  },
  {
    id: 'cmd-2',
    label: 'Checkout Flow Verification',
    category: 'QA & Monitoring',
    prompt:
      'Navigate to staging.app.internal/checkout, add a Pro Annual plan to cart, test coupon code LAUNCH20, and verify total calculation and payment form DOM state.',
    estimatedTime: '~30s',
  },
  {
    id: 'cmd-3',
    label: 'Vendor Invoice Download',
    category: 'Operations',
    prompt:
      'Log into the billing portal, filter invoices for the last 30 days, download all paid PDF receipts, and verify checksums match portal amounts.',
    estimatedTime: '~60s',
  },
  {
    id: 'cmd-4',
    label: 'Documentation Link Sweep',
    category: 'Research',
    prompt:
      'Crawl docs.zoperator.ai/v2 starting from Quickstart, detect any 404 or broken anchor links, and capture screenshots of layout regressions.',
    estimatedTime: '~40s',
  },
];

export const UI_PREVIEW_WORKFLOWS: WorkflowTemplate[] = [
  {
    id: 'wf-preview-1',
    name: 'SaaS Pricing & Feature Matrix',
    description:
      'Multi-tab extraction across competitor pricing pages with structured DOM assertion checks.',
    category: 'Data Extraction',
    schedule: 'Weekly · Mon 08:00 UTC',
    estimatedDuration: '45s',
    isPreview: true,
    promptTemplate:
      'Visit competitor pricing pages, extract plan tiers, per-seat costs, and enterprise SSO limits into structured JSON.',
    steps: [
      {
        id: 's1',
        title: 'Launch Isolated Stealth Context',
        actionType: 'navigate',
        instruction: 'Open clean Chromium profile with 1440x900 viewport.',
      },
      {
        id: 's2',
        title: 'Extract Pricing Cards',
        actionType: 'extract',
        instruction: 'Query semantic pricing containers and normalize currency.',
      },
      {
        id: 's3',
        title: 'Cross-Verify Toggle States',
        actionType: 'verify',
        instruction: 'Switch Monthly/Annual billing toggle and assert price delta.',
      },
      {
        id: 's4',
        title: 'Emit Structured Report',
        actionType: 'export',
        instruction: 'Compile verified matrix with source URLs and timestamps.',
      },
    ],
  },
  {
    id: 'wf-preview-2',
    name: 'Staging Checkout Regression',
    description:
      'End-to-end autonomous QA flow validating cart totals, promo codes, and form accessibility.',
    category: 'QA & Monitoring',
    schedule: 'On-Demand / CI Trigger',
    estimatedDuration: '30s',
    isPreview: true,
    promptTemplate:
      'Run full checkout regression on staging environment, apply test promo code, and verify payment button readiness.',
    steps: [
      {
        id: 's1',
        title: 'Navigate to Staging Storefront',
        actionType: 'navigate',
        instruction: 'Load staging storefront and wait for network idle.',
      },
      {
        id: 's2',
        title: 'Select Plan & Apply Promo',
        actionType: 'interact',
        instruction: 'Click Pro Annual CTA and enter promo code LAUNCH20.',
      },
      {
        id: 's3',
        title: 'Assert Discount & Tax Math',
        actionType: 'verify',
        instruction: 'Verify subtotal, discount line item, and final payable amount.',
      },
    ],
  },
  {
    id: 'wf-preview-3',
    name: 'Portal Compliance & Receipt Sync',
    description:
      'Automated invoice retrieval with human-in-the-loop MFA pause and PDF verification.',
    category: 'Operations',
    schedule: 'Monthly · 1st 06:00 UTC',
    estimatedDuration: '65s',
    isPreview: true,
    promptTemplate:
      'Open vendor billing portal, pause if MFA prompt appears, download last month PDFs, and verify totals.',
    steps: [
      {
        id: 's1',
        title: 'Authenticate Session',
        actionType: 'interact',
        instruction: 'Restore session cookies or request supervised MFA handoff.',
      },
      {
        id: 's2',
        title: 'Filter & Download Invoices',
        actionType: 'extract',
        instruction: 'Iterate over billing table rows and download PDF attachments.',
      },
      {
        id: 's3',
        title: 'Verify File Integrity',
        actionType: 'verify',
        instruction: 'Confirm non-empty PDF streams and match invoice IDs.',
      },
    ],
  },
];

export const UI_PREVIEW_SESSION: BrowserSession = {
  id: 'preview-session',
  label: 'Workspace Browser (Preview)',
  engine: 'Chromium',
  status: 'idle',
  currentUrl: '',
  pageTitle: 'No active webpage',
  viewport: 'Standard',
  isPreview: true,
  lastHeartbeat: new Date().toISOString(),
};

export function buildPreviewSteps(prompt: string): ExecutionStep[] {
  const now = Date.now();
  const shortTarget =
    prompt.length > 48 ? `${prompt.slice(0, 48).trim()}…` : prompt;

  return [
    {
      id: `step-${now}-1`,
      index: 1,
      action: 'Prepare Browser Session',
      target: 'Isolated workspace session',
      status: 'pending',
      timestamp: new Date(now).toISOString(),
      note: 'UI Preview simulation step — no real browser spawned',
    },
    {
      id: `step-${now}-2`,
      index: 2,
      action: 'Parse Intent & Plan DOM Route',
      target: shortTarget,
      status: 'pending',
      timestamp: new Date(now + 400).toISOString(),
    },
    {
      id: `step-${now}-3`,
      index: 3,
      action: 'Navigate & Resolve Semantic Selectors',
      selector: '[data-testid="primary-content"], main',
      status: 'pending',
      timestamp: new Date(now + 900).toISOString(),
    },
    {
      id: `step-${now}-4`,
      index: 4,
      action: 'Execute Target Interactions & Extract State',
      selector: 'table, [role="grid"], article',
      status: 'pending',
      timestamp: new Date(now + 1500).toISOString(),
    },
    {
      id: `step-${now}-5`,
      index: 5,
      action: 'Run Post-Action Verification Suite',
      target: 'DOM + Visual Integrity Check',
      status: 'pending',
      timestamp: new Date(now + 2100).toISOString(),
    },
  ];
}

export function buildPreviewVerifications(): VerificationCheck[] {
  const now = new Date().toISOString();
  return [
    {
      id: `ver-${Date.now()}-1`,
      label: 'Target DOM Stability',
      type: 'dom',
      status: 'pending',
      detail: 'Verify zero layout shift and expected semantic landmarks present.',
      confidence: 0.98,
      timestamp: now,
    },
    {
      id: `ver-${Date.now()}-2`,
      label: 'Network Idle & HTTP 2xx',
      type: 'network',
      status: 'pending',
      detail: 'Confirm no failed XHR/Fetch requests during critical action.',
      confidence: 0.99,
      timestamp: now,
    },
    {
      id: `ver-${Date.now()}-3`,
      label: 'Visual State Assertion',
      type: 'visual',
      status: 'pending',
      detail: 'Validate target element visibility and contrast within viewport.',
      confidence: 0.95,
      timestamp: now,
    },
  ];
}
