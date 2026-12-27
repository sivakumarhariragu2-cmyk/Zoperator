import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { OperatorProvider } from '../../context/OperatorContext';
import { apiClient } from '../../services/api';
import type { TaskContinueResult, TaskRun } from '../../types/zoperator';
import { ReportsHistoryView } from './ReportsHistoryView';
import { TaskCentreView } from './TaskCentreView';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function setupMocks(tasks: TaskRun[]) {
  vi.spyOn(apiClient, 'checkHealth').mockResolvedValue({
    status: 'connected',
    backendVersion: '0.1.0',
    activeWorkers: 0,
    browserPoolAvailable: 1,
    lastCheckedAt: '2026-12-27T05:00:00Z',
  });
  vi.spyOn(apiClient, 'listTasks').mockResolvedValue(tasks);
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

describe('Continue Previous Task UI', () => {
  it('shows Continue Task separately from Replay Plan and Re-run with AI, submits command, and displays lineage', async () => {
    const parentTask: TaskRun = {
      id: 'task-cw-parent-1',
      prompt: 'Compare Samsung Galaxy S24 across Flipkart and Amazon',
      mode: 'cross_website',
      status: 'partial_success',
      createdAt: '2026-12-27T05:00:00Z',
      plan: {
        task_objective: 'Compare Samsung Galaxy S24',
        ordered_steps: [
          {
            step_number: 1,
            action_type: 'navigate',
            target_description: 'https://www.flipkart.com/',
            expected_outcome: 'Loaded',
            verification_criteria: 'Loaded',
          },
        ],
        verification_criteria: ['Compared'],
      },
      extractedData: [{ title: 'Samsung Galaxy S24', price: '₹74,999' }],
      steps: [],
      verifications: [],
    };

    const continuedTask: TaskRun = {
      id: 'task-cont-child-2',
      parentTaskId: 'task-cw-parent-1',
      prompt: 'Export results to Excel',
      mode: 'autonomous',
      status: 'completed',
      createdAt: '2026-12-27T05:02:00Z',
      targetUrl: 'C:\\Users\\Test\\Documents\\Samsung_S24_Comparison.xlsx',
      extractedData: [{ title: 'Samsung Galaxy S24', price: '₹74,999' }],
      structuredResults: {
        type: 'generic',
        records: [
          {
            file_path: 'C:\\Users\\Test\\Documents\\Samsung_S24_Comparison.xlsx',
            rows_written: 1,
            source_task_id: 'task-cw-parent-1',
            routing_mode: 'export_excel',
          },
        ],
        totalExtracted: 1,
      },
      steps: [],
      verifications: [],
    };

    const contResult: TaskContinueResult = {
      continuationTaskId: 'task-cont-child-2',
      parentTaskId: 'task-cw-parent-1',
      routingMode: 'export_excel',
      status: 'completed',
      task: continuedTask,
    };

    setupMocks([parentTask]);
    vi.spyOn(apiClient, 'listTasks')
      .mockResolvedValueOnce([parentTask])
      .mockResolvedValue([continuedTask, parentTask]);
    const continueSpy = vi
      .spyOn(apiClient, 'continueTask')
      .mockResolvedValueOnce(contResult);

    render(
      <OperatorProvider>
        <TaskCentreView />
      </OperatorProvider>
    );

    expect(await screen.findByRole('button', { name: /replay plan/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /re-run with ai/i })).toBeInTheDocument();
    const continueBtn = screen.getByRole('button', { name: /continue task/i });
    expect(continueBtn).toBeInTheDocument();

    fireEvent.click(continueBtn);

    expect(await screen.findByText(/Continue Previous Task/i)).toBeInTheDocument();
    expect(screen.getByText(/1 extracted record\(s\) available/i)).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/next instruction/i), {
      target: { value: 'Export results to Excel' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^run$/i }));

    await waitFor(() => {
      expect(continueSpy).toHaveBeenCalledWith('task-cw-parent-1', 'Export results to Excel');
    });

    expect(await screen.findByText(/Continued from task-cw-parent-1/i)).toBeInTheDocument();
    expect(screen.getByText(/Continuation Export Summary/i)).toBeInTheDocument();
    expect(screen.getByText(/Verified & Saved/i)).toBeInTheDocument();
    expect(screen.getByText(/Samsung_S24_Comparison\.xlsx/i)).toBeInTheDocument();
  });

  it('supports Continue Task action in ReportsHistoryView', async () => {
    const parentTask: TaskRun = {
      id: 'task-hist-1',
      prompt: 'Extract product list',
      mode: 'autonomous',
      status: 'completed',
      createdAt: '2026-12-27T05:00:00Z',
      steps: [],
      verifications: [],
    };

    setupMocks([parentTask]);
    render(
      <OperatorProvider>
        <ReportsHistoryView />
      </OperatorProvider>
    );

    const continueBtn = await screen.findByRole('button', { name: /continue task/i });
    fireEvent.click(continueBtn);
    expect(await screen.findByText(/Continue Previous Task/i)).toBeInTheDocument();
  });
});
