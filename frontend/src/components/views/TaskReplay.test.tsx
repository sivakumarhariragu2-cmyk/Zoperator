import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { OperatorProvider } from '../../context/OperatorContext';
import { apiClient } from '../../services/api';
import type { TaskReplayResult, TaskRun } from '../../types/zoperator';
import { ExecutionVerificationView } from './ExecutionVerificationView';
import { ReportsHistoryView } from './ReportsHistoryView';
import { TaskCentreView } from './TaskCentreView';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const plannedTask: TaskRun = {
  id: 'task-orig-1',
  prompt: 'Open example.com and extract heading',
  mode: 'autonomous',
  status: 'completed',
  createdAt: '2026-12-26T13:00:00Z',
  plan: {
    task_objective: 'Extract heading',
    ordered_steps: [
      {
        step_number: 1,
        action_type: 'navigate',
        target_description: 'https://example.com',
        expected_outcome: 'Page loads',
        verification_criteria: 'h1 visible',
      },
    ],
    verification_criteria: ['h1 visible'],
    provider: 'gemini',
  },
  steps: [],
  verifications: [],
};

const unplannedTask: TaskRun = {
  id: 'task-noplan-2',
  prompt: 'Failed before planning',
  mode: 'autonomous',
  status: 'failed',
  createdAt: '2026-12-26T12:50:00Z',
  plan: null,
  steps: [],
  verifications: [],
};

function setupBackendMocks(initialTasks: TaskRun[] = [plannedTask, unplannedTask]) {
  vi.spyOn(apiClient, 'checkHealth').mockResolvedValue({
    status: 'connected',
    backendVersion: '0.1.0',
    activeWorkers: 0,
    browserPoolAvailable: 1,
    lastCheckedAt: '2026-12-26T13:45:00Z',
  });
  vi.spyOn(apiClient, 'listTasks').mockResolvedValue(initialTasks);
  vi.spyOn(apiClient, 'listWorkflows').mockResolvedValue([]);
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

describe('Deterministic Task Replay UI', () => {
  it('shows Replay Plan only for planned tasks, keeps Re-run with AI separate, and displays replay lineage', async () => {
    setupBackendMocks();

    const replayedTask: TaskRun = {
      ...plannedTask,
      id: 'task-replay-99',
      parentTaskId: 'task-orig-1',
      status: 'completed',
      createdAt: '2026-12-26T13:46:00Z',
    };
    const replayResult: TaskReplayResult = {
      replayTaskId: 'task-replay-99',
      parentTaskId: 'task-orig-1',
      status: 'completed',
      task: replayedTask,
    };

    const replaySpy = vi.spyOn(apiClient, 'replayTask').mockResolvedValue(replayResult);
    const createTaskSpy = vi.spyOn(apiClient, 'createTask');

    render(
      <OperatorProvider>
        <TaskCentreView />
      </OperatorProvider>
    );

    // Only 1 Replay Plan button (for plannedTask, not unplannedTask), while both have Re-run with AI
    const replayButtons = await screen.findAllByRole('button', { name: /replay plan/i });
    expect(replayButtons).toHaveLength(1);
    expect(screen.getAllByRole('button', { name: /re-run with ai/i })).toHaveLength(2);

    fireEvent.click(replayButtons[0]);

    await waitFor(() => {
      expect(replaySpy).toHaveBeenCalledWith('task-orig-1');
    });
    expect(createTaskSpy).not.toHaveBeenCalled();

    // New replay task and lineage badge appear
    expect(await screen.findByText('task-replay-99')).toBeInTheDocument();
    expect(screen.getByText('Replayed from task-orig-1')).toBeInTheDocument();
  });

  it('handles replay API errors gracefully without mutating original task', async () => {
    setupBackendMocks([plannedTask]);
    vi.spyOn(apiClient, 'replayTask').mockRejectedValue(
      new Error('Task has no stored execution plan')
    );

    render(
      <OperatorProvider>
        <TaskCentreView />
      </OperatorProvider>
    );

    const replayBtn = await screen.findByRole('button', { name: /replay plan/i });
    fireEvent.click(replayBtn);

    await waitFor(() => {
      expect(apiClient.replayTask).toHaveBeenCalledWith('task-orig-1');
    });
    expect(screen.getByText('task-orig-1')).toBeInTheDocument();
  });

  it('supports Replay Plan and displays lineage in ReportsHistoryView', async () => {
    const replayedTask: TaskRun = {
      ...plannedTask,
      id: 'task-replay-55',
      parentTaskId: 'task-orig-1',
    };
    setupBackendMocks([plannedTask, replayedTask]);
    const replaySpy = vi.spyOn(apiClient, 'replayTask').mockResolvedValue({
      replayTaskId: 'task-replay-56',
      parentTaskId: 'task-orig-1',
      status: 'completed',
      task: { ...plannedTask, id: 'task-replay-56', parentTaskId: 'task-orig-1' },
    });

    render(
      <OperatorProvider>
        <ReportsHistoryView />
      </OperatorProvider>
    );

    expect(await screen.findByText('Replayed from task-orig-1')).toBeInTheDocument();
    const replayButtons = screen.getAllByRole('button', { name: /replay plan/i });
    fireEvent.click(replayButtons[0]);

    await waitFor(() => {
      expect(replaySpy).toHaveBeenCalledWith('task-orig-1');
    });
  });

  it('supports Replay Step in ExecutionVerificationView, navigates to replay task, shows Inherited & lineage, and handles errors', async () => {
    const multiStepSource: TaskRun = {
      ...plannedTask,
      id: 'task-step-src-1',
      status: 'failed',
      plan: {
        task_objective: 'Navigate and extract',
        ordered_steps: [
          {
            step_number: 1,
            action_type: 'navigate',
            target_description: 'https://example.com',
            expected_outcome: 'Loaded',
            verification_criteria: 'Loaded',
          },
          {
            step_number: 2,
            action_type: 'extract',
            target_description: 'h1',
            expected_outcome: 'Extracted',
            verification_criteria: 'Extracted',
          },
        ],
        verification_criteria: ['Extracted'],
        provider: 'gemini',
      },
      steps: [
        {
          id: 'st-1',
          index: 1,
          action: 'navigate',
          target: 'https://example.com',
          status: 'completed',
          durationMs: 200,
          timestamp: '2026-12-26T13:00:00Z',
          note: 'Loaded page',
        },
        {
          id: 'st-2',
          index: 2,
          action: 'extract',
          target: 'h1',
          status: 'failed',
          durationMs: 300,
          timestamp: '2026-12-26T13:00:01Z',
          note: 'Timeout',
        },
      ],
    };

    const stepReplayTask: TaskRun = {
      ...multiStepSource,
      id: 'task-step-child-2',
      parentTaskId: 'task-step-src-1',
      status: 'completed',
      steps: [
        {
          id: 'st-c1',
          index: 1,
          action: 'navigate',
          target: 'https://example.com',
          status: 'completed',
          durationMs: 200,
          timestamp: '2026-12-26T13:50:00Z',
          note: 'Loaded page [Inherited from parent task]',
        },
        {
          id: 'st-c2',
          index: 2,
          action: 'extract',
          target: 'h1',
          status: 'completed',
          durationMs: 180,
          timestamp: '2026-12-26T13:50:01Z',
          note: 'Extracted 1 record',
        },
      ],
    };

    setupBackendMocks([multiStepSource]);
    const stepSpy = vi
      .spyOn(apiClient, 'replayTaskStep')
      .mockRejectedValueOnce(new Error('Browser launch failed'))
      .mockResolvedValueOnce({
        replayTaskId: 'task-step-child-2',
        parentTaskId: 'task-step-src-1',
        status: 'completed',
        task: stepReplayTask,
      });

    render(
      <OperatorProvider>
        <ExecutionVerificationView />
      </OperatorProvider>
    );

    const replayStep2Btn = await screen.findByRole('button', { name: /replay step 2/i });
    expect(screen.getByRole('button', { name: /replay step 1/i })).toBeInTheDocument();

    // First click fails -> shows error banner
    fireEvent.click(replayStep2Btn);
    expect(await screen.findByText(/Unable to replay from Step 2/i)).toBeInTheDocument();

    // Second click succeeds -> navigates to new replay task, shows Inherited & lineage
    fireEvent.click(screen.getByRole('button', { name: /replay step 2/i }));
    await waitFor(() => {
      expect(stepSpy).toHaveBeenLastCalledWith('task-step-src-1', 2);
    });

    expect(await screen.findByText('Replayed from task-step-src-1')).toBeInTheDocument();
    expect(screen.getByText('Inherited')).toBeInTheDocument();
  });

  it('hides mid-plan Replay Step buttons for unsupported stateful Excel workflows', async () => {
    const excelTask: TaskRun = {
      id: 'task-excel-1',
      prompt: 'Create Excel sheet',
      mode: 'autonomous',
      status: 'completed',
      createdAt: '2026-12-26T13:00:00Z',
      plan: {
        task_objective: 'Excel workbook',
        ordered_steps: [
          {
            step_number: 1,
            action_type: 'excel_create',
            target_description: 'test.xlsx',
            expected_outcome: 'Created',
            verification_criteria: 'Created',
          },
          {
            step_number: 2,
            action_type: 'excel_save',
            target_description: 'test.xlsx',
            expected_outcome: 'Saved',
            verification_criteria: 'Saved',
          },
        ],
        verification_criteria: ['Saved'],
      },
      steps: [
        {
          id: 'ex-1',
          index: 1,
          action: 'excel_create',
          status: 'completed',
          timestamp: '2026-12-26T13:00:00Z',
        },
        {
          id: 'ex-2',
          index: 2,
          action: 'excel_save',
          status: 'completed',
          timestamp: '2026-12-26T13:00:01Z',
        },
      ],
      verifications: [],
    };
    setupBackendMocks([excelTask]);

    render(
      <OperatorProvider>
        <ExecutionVerificationView />
      </OperatorProvider>
    );

    expect(await screen.findByRole('button', { name: /replay step 1/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /replay step 2/i })).not.toBeInTheDocument();
  });

  it('re-runs a cross_website task preserving cross_website mode without validation error', async () => {
    const cwTask: TaskRun = {
      id: 'task-cw-src-1',
      prompt: 'Compare Apple iPhone 15 128GB Black across Flipkart, Amazon and Croma',
      mode: 'cross_website',
      status: 'partial_success',
      createdAt: '2026-12-26T18:00:00Z',
      steps: [],
      verifications: [],
    };
    const cwCreated: TaskRun = {
      ...cwTask,
      id: 'task-cw-rerun-2',
      status: 'queued',
    };
    const cwFinished: TaskRun = {
      ...cwCreated,
      status: 'partial_success',
    };
    setupBackendMocks([cwTask]);
    const createSpy = vi.spyOn(apiClient, 'createTask').mockResolvedValueOnce(cwCreated);
    const runSpy = vi.spyOn(apiClient, 'runTask').mockResolvedValueOnce(cwFinished);

    render(
      <OperatorProvider>
        <TaskCentreView />
      </OperatorProvider>
    );

    const rerunBtn = await screen.findByRole('button', { name: /re-run with ai/i });
    fireEvent.click(rerunBtn);

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          prompt: cwTask.prompt,
          mode: 'cross_website',
        })
      );
      expect(runSpy).toHaveBeenCalledWith('task-cw-rerun-2');
    });
  });
});
