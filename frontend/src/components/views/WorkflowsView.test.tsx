import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { OperatorProvider } from '../../context/OperatorContext';
import { apiClient } from '../../services/api';
import type { TaskRun, WorkflowTemplate } from '../../types/zoperator';
import { WorkflowsView } from './WorkflowsView';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function mockConnectedEmptyBackend() {
  vi.spyOn(apiClient, 'checkHealth').mockResolvedValue({
    status: 'connected',
    backendVersion: '0.1.0',
    activeWorkers: 0,
    browserPoolAvailable: 1,
    lastCheckedAt: '2026-12-25T12:00:00Z',
  });
  vi.spyOn(apiClient, 'listTasks').mockResolvedValue([]);
  vi.spyOn(apiClient, 'listSessions').mockResolvedValue([]);
  vi.spyOn(apiClient, 'getGmailStatus').mockResolvedValue({
    configured: false,
    connected: false,
    email: null,
    scopes: [],
    tokenExpired: false,
    message: null,
  });
}

describe('WorkflowsView', () => {
  it('shows empty state when backend has no workflows instead of preview data', async () => {
    mockConnectedEmptyBackend();
    vi.spyOn(apiClient, 'listWorkflows').mockResolvedValue([]);

    render(
      <OperatorProvider>
        <WorkflowsView />
      </OperatorProvider>
    );

    expect(await screen.findByText('No workflows saved yet')).toBeInTheDocument();
    expect(screen.queryByText('SaaS Pricing & Feature Matrix')).not.toBeInTheDocument();
  });

  it('supports create, edit, parameterized Run Now, and delete', async () => {
    mockConnectedEmptyBackend();
    vi.spyOn(apiClient, 'listWorkflows').mockResolvedValue([]);

    const createdWf: WorkflowTemplate = {
      id: 'wf-test-1',
      name: 'Product Price Watch',
      description: 'Check product prices',
      category: 'Data Extraction',
      schedule: 'On-Demand',
      estimatedDuration: '~45s',
      promptTemplate: 'Search for {{query}} on example.com.',
      parameters: [{ name: 'query', label: 'query', defaultValue: '', required: true }],
      steps: [],
      runCount: 0,
    };
    const updatedWf: WorkflowTemplate = {
      ...createdWf,
      name: 'Product Price Watch v2',
    };
    const createdTask: TaskRun = {
      id: 'task-wf-1',
      prompt: 'Search for laptop on example.com.',
      mode: 'autonomous',
      status: 'completed',
      createdAt: '2026-12-25T12:05:00Z',
      workflowId: 'wf-test-1',
      steps: [],
      verifications: [],
    };

    const createSpy = vi.spyOn(apiClient, 'createWorkflow').mockResolvedValue(createdWf);
    const updateSpy = vi.spyOn(apiClient, 'updateWorkflow').mockResolvedValue(updatedWf);
    const runSpy = vi.spyOn(apiClient, 'runWorkflow').mockResolvedValue({
      workflowId: 'wf-test-1',
      taskId: 'task-wf-1',
      status: 'completed',
      renderedPrompt: 'Search for laptop on example.com.',
      runCount: 1,
      lastRunAt: '2026-12-25T12:05:10Z',
      task: createdTask,
    });
    const deleteSpy = vi.spyOn(apiClient, 'deleteWorkflow').mockResolvedValue(undefined);

    render(
      <OperatorProvider>
        <WorkflowsView />
      </OperatorProvider>
    );

    await screen.findByText('No workflows saved yet');

    // Create workflow
    fireEvent.click(screen.getAllByRole('button', { name: /create workflow/i })[0]);
    fireEvent.change(screen.getByPlaceholderText(/Flipkart Top 5 Product Search/i), {
      target: { value: 'Product Price Watch' },
    });
    fireEvent.change(screen.getByPlaceholderText(/Use \{\{param\}\} placeholders/i), {
      target: { value: 'Search for {{query}} on example.com.' },
    });
    fireEvent.click(screen.getByRole('button', { name: /save workflow/i }));

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledTimes(1);
    });
    expect(await screen.findByText('Product Price Watch')).toBeInTheDocument();

    // Edit workflow
    fireEvent.click(screen.getByRole('button', { name: /edit product price watch/i }));
    fireEvent.change(screen.getByPlaceholderText(/Flipkart Top 5 Product Search/i), {
      target: { value: 'Product Price Watch v2' },
    });
    fireEvent.click(screen.getByRole('button', { name: /update workflow/i }));

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith(
        'wf-test-1',
        expect.objectContaining({ name: 'Product Price Watch v2' })
      );
    });
    expect(await screen.findByText('Product Price Watch v2')).toBeInTheDocument();

    // Run Now with runtime parameter (including Markdown-wrapped URL normalization)
    fireEvent.click(screen.getByRole('button', { name: /run now/i }));
    fireEvent.change(screen.getByPlaceholderText(/Enter query/i), {
      target: { value: '[https://www.wikipedia.org](https://www.wikipedia.org)' },
    });
    fireEvent.click(screen.getByRole('button', { name: /execute workflow/i }));

    await waitFor(() => {
      expect(runSpy).toHaveBeenCalledWith(
        'wf-test-1',
        expect.objectContaining({ parameters: { query: 'https://www.wikipedia.org' } })
      );
    });
    expect(await screen.findByText('task-wf-1')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /open in task centre/i })).toBeInTheDocument();

    // Delete workflow
    fireEvent.click(screen.getByRole('button', { name: /delete product price watch v2/i }));
    fireEvent.click(screen.getByRole('button', { name: /confirm delete/i }));

    await waitFor(() => {
      expect(deleteSpy).toHaveBeenCalledWith('wf-test-1');
    });
    expect(await screen.findByText('No workflows saved yet')).toBeInTheDocument();
  });

  it('displays workflow run history analytics, pagination, error retry, and empty state', async () => {
    mockConnectedEmptyBackend();
    const wf: WorkflowTemplate = {
      id: 'wf-hist-1',
      name: 'Analytics Playbook',
      description: 'Check metrics',
      category: 'Operations',
      schedule: 'On-Demand',
      estimatedDuration: '~30s',
      promptTemplate: 'Run analytics check',
      steps: [],
      runCount: 2,
    };
    vi.spyOn(apiClient, 'listWorkflows').mockResolvedValue([wf]);

    const runsSpy = vi
      .spyOn(apiClient, 'getWorkflowRuns')
      .mockRejectedValueOnce(new Error('Network timeout'))
      .mockResolvedValueOnce({
        workflowId: 'wf-hist-1',
        workflowName: 'Analytics Playbook',
        limit: 5,
        offset: 0,
        total: 6,
        hasMore: true,
        stats: {
          totalRuns: 6,
          successfulRuns: 4,
          failedRuns: 2,
          successRate: 66.7,
          lastRunAt: '2026-12-25T12:10:00Z',
        },
        runs: [
          {
            taskId: 'task-run-6',
            status: 'failed',
            prompt: 'Run analytics check',
            mode: 'autonomous',
            createdAt: '2026-12-25T12:10:00Z',
            startedAt: '2026-12-25T12:10:00Z',
            completedAt: '2026-12-25T12:10:02Z',
            durationMs: 2100,
            errorMessage: 'Target button not visible',
          },
        ],
      })
      .mockResolvedValueOnce({
        workflowId: 'wf-hist-1',
        workflowName: 'Analytics Playbook',
        limit: 5,
        offset: 5,
        total: 6,
        hasMore: false,
        stats: {
          totalRuns: 6,
          successfulRuns: 4,
          failedRuns: 2,
          successRate: 66.7,
          lastRunAt: '2026-12-25T12:10:00Z',
        },
        runs: [
          {
            taskId: 'task-run-1',
            status: 'completed',
            prompt: 'Run analytics check',
            mode: 'autonomous',
            createdAt: '2026-12-25T11:00:00Z',
            startedAt: '2026-12-25T11:00:00Z',
            completedAt: '2026-12-25T11:00:01Z',
            durationMs: 900,
          },
        ],
      });

    render(
      <OperatorProvider>
        <WorkflowsView />
      </OperatorProvider>
    );

    await screen.findByText('Analytics Playbook');

    // Open Run History modal -> first call fails, shows error + Retry
    fireEvent.click(screen.getByRole('button', { name: /history analytics playbook/i }));
    expect(await screen.findByText('Network timeout')).toBeInTheDocument();

    // Retry succeeds -> shows stats & first page
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));
    expect(await screen.findByText('66.7%')).toBeInTheDocument();
    expect(screen.getByText('task-run-6')).toBeInTheDocument();
    expect(screen.getByText('Target button not visible')).toBeInTheDocument();
    expect(screen.getByText(/Duration: 2\.1s/i)).toBeInTheDocument();

    // Paginate Next -> loads offset 5
    fireEvent.click(screen.getByRole('button', { name: /^next$/i }));
    await waitFor(() => {
      expect(runsSpy).toHaveBeenLastCalledWith('wf-hist-1', 5, 5);
    });
    expect(await screen.findByText('task-run-1')).toBeInTheDocument();
  });

  it('displays Replay Saved Steps mode badge, allows changing executionMode, and runs saved steps', async () => {
    mockConnectedEmptyBackend();
    const replayWf: WorkflowTemplate = {
      id: 'wf-replay-1',
      name: 'Deterministic WF',
      description: 'Replay steps',
      category: 'Operations',
      schedule: 'On-Demand',
      estimatedDuration: '~20s',
      promptTemplate: 'Open example.com',
      executionMode: 'replay_steps',
      steps: [
        {
          id: 's1',
          title: 'Open Example',
          actionType: 'navigate',
          instruction: 'Load example.com',
          target: 'https://example.com',
        },
      ],
      runCount: 0,
    };
    vi.spyOn(apiClient, 'listWorkflows').mockResolvedValue([replayWf]);
    const updateSpy = vi.spyOn(apiClient, 'updateWorkflow').mockResolvedValue({
      ...replayWf,
      executionMode: 'ai_plan',
    });
    const runSpy = vi.spyOn(apiClient, 'runWorkflow').mockResolvedValue({
      workflowId: 'wf-replay-1',
      taskId: 'task-replay-wf-1',
      status: 'completed',
      renderedPrompt: 'Open example.com',
      runCount: 1,
      lastRunAt: '2026-12-26T14:05:00Z',
      task: {
        id: 'task-replay-wf-1',
        workflowId: 'wf-replay-1',
        prompt: 'Open example.com',
        mode: 'autonomous',
        status: 'completed',
        createdAt: '2026-12-26T14:05:00Z',
        steps: [],
        verifications: [],
      },
    });

    render(
      <OperatorProvider>
        <WorkflowsView />
      </OperatorProvider>
    );

    expect(await screen.findByText('Replay Saved Steps')).toBeInTheDocument();

    // Run Now executes replay_steps workflow
    fireEvent.click(screen.getByRole('button', { name: /run now/i }));
    await waitFor(() => {
      expect(runSpy).toHaveBeenCalledWith('wf-replay-1', expect.any(Object));
    });
    expect(await screen.findByText('task-replay-wf-1')).toBeInTheDocument();

    // Edit executionMode to ai_plan
    fireEvent.click(screen.getByRole('button', { name: /edit deterministic wf/i }));
    fireEvent.change(screen.getByLabelText(/execution mode/i), {
      target: { value: 'ai_plan' },
    });
    fireEvent.click(screen.getByRole('button', { name: /update workflow/i }));

    await waitFor(() => {
      expect(updateSpy).toHaveBeenCalledWith(
        'wf-replay-1',
        expect.objectContaining({ executionMode: 'ai_plan' })
      );
    });
  });

  it('prevents saving replay_steps without valid steps and allows importing a completed task plan', async () => {
    mockConnectedEmptyBackend();
    const completedWithPlan: TaskRun = {
      id: 'task-completed-plan-1',
      prompt: 'Open https://example.com and extract h1',
      mode: 'autonomous',
      status: 'completed',
      createdAt: '2026-12-26T14:30:00Z',
      plan: {
        task_objective: 'Extract h1',
        ordered_steps: [
          {
            step_number: 1,
            action_type: 'navigate',
            target_description: 'https://example.com',
            expected_outcome: 'The browser successfully loads https://example.com.',
            verification_criteria: 'Loaded',
          },
        ],
        verification_criteria: ['Loaded'],
      },
      steps: [],
      verifications: [],
    };
    vi.spyOn(apiClient, 'listTasks').mockResolvedValue([completedWithPlan]);
    vi.spyOn(apiClient, 'listWorkflows').mockResolvedValue([]);
    const createSpy = vi.spyOn(apiClient, 'createWorkflow').mockResolvedValue({
      id: 'wf-imported-1',
      name: 'Imported Replay WF',
      description: '',
      category: 'Operations',
      schedule: 'On-Demand',
      estimatedDuration: '~45s',
      promptTemplate: completedWithPlan.prompt,
      executionMode: 'replay_steps',
      steps: [
        {
          id: 's1',
          title: 'https://example.com',
          actionType: 'navigate',
          instruction: 'Loaded',
          target: 'https://example.com',
        },
      ],
      sourceTaskId: 'task-completed-plan-1',
      runCount: 0,
    });

    render(
      <OperatorProvider>
        <WorkflowsView />
      </OperatorProvider>
    );

    await screen.findByText('No workflows saved yet');
    fireEvent.click(screen.getAllByRole('button', { name: /create workflow/i })[0]);

    fireEvent.change(screen.getByPlaceholderText(/Flipkart Top 5 Product Search/i), {
      target: { value: 'Imported Replay WF' },
    });
    fireEvent.change(screen.getByPlaceholderText(/Use \{\{param\}\} placeholders/i), {
      target: { value: 'Open {{url}} and extract h1' },
    });
    fireEvent.change(screen.getByLabelText(/execution mode/i), {
      target: { value: 'replay_steps' },
    });

    // Attempt save without steps -> blocked with clear validation error
    fireEvent.click(screen.getByRole('button', { name: /save workflow/i }));
    expect(
      await screen.findByText(/Replay Saved Steps requires a valid stored execution plan/i)
    ).toBeInTheDocument();
    expect(createSpy).not.toHaveBeenCalled();

    // Import steps from completed task -> auto-parameterizes navigate target to {{url}}
    fireEvent.change(screen.getByLabelText(/import plan from completed task/i), {
      target: { value: 'task-completed-plan-1' },
    });
    fireEvent.click(screen.getByRole('button', { name: /save workflow/i }));

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          executionMode: 'replay_steps',
          sourceTaskId: 'task-completed-plan-1',
          steps: [
            expect.objectContaining({
              actionType: 'navigate',
              target: '{{url}}',
              instruction: 'The browser successfully loads {{url}}.',
            }),
          ],
        })
      );
    });
  });
});
