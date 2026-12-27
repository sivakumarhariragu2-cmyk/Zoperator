import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { OperatorProvider } from '../../context/OperatorContext';
import { apiClient } from '../../services/api';
import type { TaskRun, WorkflowTemplate } from '../../types/zoperator';
import { ReportsHistoryView } from './ReportsHistoryView';
import { TaskCentreView } from './TaskCentreView';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const completedTask: TaskRun = {
  id: 'task-done-1',
  prompt: 'Extract top 5 headlines from example.com',
  mode: 'autonomous',
  status: 'completed',
  createdAt: '2026-12-25T12:10:00Z',
  durationMs: 3200,
  plan: {
    task_objective: 'Extract headlines',
    ordered_steps: [],
    verification_criteria: [],
    provider: 'gemini',
  },
  steps: [],
  verifications: [],
};

const failedTask: TaskRun = {
  id: 'task-fail-1',
  prompt: 'Broken run',
  mode: 'autonomous',
  status: 'failed',
  createdAt: '2026-12-25T12:00:00Z',
  steps: [],
  verifications: [],
};

function setupConnectedMocks() {
  vi.spyOn(apiClient, 'checkHealth').mockResolvedValue({
    status: 'connected',
    backendVersion: '0.1.0',
    activeWorkers: 0,
    browserPoolAvailable: 1,
    lastCheckedAt: '2026-12-25T12:15:00Z',
  });
  vi.spyOn(apiClient, 'listTasks').mockResolvedValue([completedTask, failedTask]);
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

describe('Save as Workflow UI', () => {
  it('saves a completed task as workflow from TaskCentreView and shows link to Workflows', async () => {
    setupConnectedMocks();
    const savedWf: WorkflowTemplate = {
      id: 'wf-from-task-1',
      name: 'Headlines Workflow',
      description: 'Extract headlines',
      category: 'Data Extraction',
      schedule: 'On-Demand',
      estimatedDuration: '~3s',
      promptTemplate: completedTask.prompt,
      steps: [],
      sourceTaskId: completedTask.id,
      runCount: 0,
    };
    const saveSpy = vi.spyOn(apiClient, 'saveTaskAsWorkflow').mockResolvedValue(savedWf);

    render(
      <OperatorProvider>
        <TaskCentreView />
      </OperatorProvider>
    );

    const saveButtons = await screen.findAllByRole('button', { name: /save as workflow/i });
    expect(saveButtons).toHaveLength(1);

    fireEvent.click(saveButtons[0]);
    fireEvent.change(screen.getByPlaceholderText(/Enter workflow name/i), {
      target: { value: 'Headlines Workflow' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^save workflow$/i }));

    await waitFor(() => {
      expect(saveSpy).toHaveBeenCalledWith(
        'task-done-1',
        expect.objectContaining({ name: 'Headlines Workflow' })
      );
    });

    expect(await screen.findByRole('button', { name: /view in workflows/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /saved as workflow/i })).toBeDisabled();
  });

  it('saves a completed task as workflow from ReportsHistoryView', async () => {
    setupConnectedMocks();
    const savedWf: WorkflowTemplate = {
      id: 'wf-from-report-1',
      name: 'Report Workflow',
      description: 'Extract headlines',
      category: 'Operations',
      schedule: 'On-Demand',
      estimatedDuration: '~3s',
      promptTemplate: completedTask.prompt,
      steps: [],
      sourceTaskId: completedTask.id,
      runCount: 0,
    };
    const saveSpy = vi.spyOn(apiClient, 'saveTaskAsWorkflow').mockResolvedValue(savedWf);

    render(
      <OperatorProvider>
        <ReportsHistoryView />
      </OperatorProvider>
    );

    const saveBtn = await screen.findByRole('button', { name: /save as workflow/i });
    fireEvent.click(saveBtn);
    fireEvent.change(screen.getByPlaceholderText(/Enter workflow name/i), {
      target: { value: 'Report Workflow' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^save workflow$/i }));

    await waitFor(() => {
      expect(saveSpy).toHaveBeenCalledWith(
        'task-done-1',
        expect.objectContaining({ name: 'Report Workflow' })
      );
    });

    expect(await screen.findByRole('button', { name: /view in workflows/i })).toBeInTheDocument();
  });
});
