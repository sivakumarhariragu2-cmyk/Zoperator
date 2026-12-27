import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { OperatorProvider } from '../../context/OperatorContext';
import { apiClient } from '../../services/api';
import type { TaskRun } from '../../types/zoperator';
import { ExecutionVerificationView } from './ExecutionVerificationView';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const sampleTask: TaskRun = {
  id: 'task-logs-1',
  prompt: 'Open example.com and extract h1',
  mode: 'autonomous',
  status: 'completed',
  createdAt: '2026-12-26T13:50:00Z',
  steps: [],
  verifications: [],
};

function setupConnected(task: TaskRun = sampleTask) {
  vi.spyOn(apiClient, 'checkHealth').mockResolvedValue({
    status: 'connected',
    backendVersion: '0.1.0',
    activeWorkers: 0,
    browserPoolAvailable: 1,
    lastCheckedAt: '2026-12-26T13:55:00Z',
  });
  vi.spyOn(apiClient, 'listTasks').mockResolvedValue([task]);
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

describe('Execution Logs UI', () => {
  it('shows empty state when no execution logs exist', async () => {
    setupConnected();
    vi.spyOn(apiClient, 'getTaskLogs').mockResolvedValue({
      taskId: 'task-logs-1',
      limit: 20,
      offset: 0,
      total: 0,
      hasMore: false,
      logs: [],
    });

    render(
      <OperatorProvider>
        <ExecutionVerificationView />
      </OperatorProvider>
    );

    expect(await screen.findByText('No execution logs recorded yet')).toBeInTheDocument();
  });

  it('handles loading, error retry, chronological rendering, pagination, and refresh', async () => {
    setupConnected();
    const logsSpy = vi
      .spyOn(apiClient, 'getTaskLogs')
      .mockRejectedValueOnce(new Error('Database timeout'))
      .mockResolvedValueOnce({
        taskId: 'task-logs-1',
        limit: 20,
        offset: 0,
        total: 25,
        hasMore: true,
        logs: [
          {
            id: 'log-1',
            level: 'INFO',
            source: 'api',
            message: 'Task queued',
            stepNumber: null,
            metadata: null,
            createdAt: '2026-12-26T13:50:00Z',
          },
          {
            id: 'log-2',
            level: 'ERROR',
            source: 'browser_engine',
            message: 'Element selector failed',
            stepNumber: 2,
            metadata: { selector: '#missing' },
            createdAt: '2026-12-26T13:50:05Z',
          },
        ],
      })
      .mockResolvedValueOnce({
        taskId: 'task-logs-1',
        limit: 20,
        offset: 20,
        total: 25,
        hasMore: false,
        logs: [
          {
            id: 'log-21',
            level: 'INFO',
            source: 'orchestrator',
            message: 'Task completed',
            stepNumber: 3,
            metadata: null,
            createdAt: '2026-12-26T13:50:10Z',
          },
        ],
      })
      .mockResolvedValueOnce({
        taskId: 'task-logs-1',
        limit: 20,
        offset: 20,
        total: 25,
        hasMore: false,
        logs: [
          {
            id: 'log-21',
            level: 'INFO',
            source: 'orchestrator',
            message: 'Task completed (refreshed)',
            stepNumber: 3,
            metadata: null,
            createdAt: '2026-12-26T13:50:10Z',
          },
        ],
      });

    render(
      <OperatorProvider>
        <ExecutionVerificationView />
      </OperatorProvider>
    );

    // Error state + Retry
    expect(await screen.findByText('Database timeout')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /retry/i }));

    // Chronological logs rendered with severity, source, step badge, and metadata
    expect(await screen.findByText('Task queued')).toBeInTheDocument();
    expect(screen.getByText('Element selector failed')).toBeInTheDocument();
    expect(screen.getByText('Step 2')).toBeInTheDocument();
    expect(screen.getByText('browser_engine')).toBeInTheDocument();
    expect(screen.getByText(/\{"selector":"#missing"\}/)).toBeInTheDocument();

    // Paginate Next
    fireEvent.click(screen.getByRole('button', { name: /next logs/i }));
    await waitFor(() => {
      expect(logsSpy).toHaveBeenCalledWith('task-logs-1', 20, 20);
    });
    expect(await screen.findByText('Task completed')).toBeInTheDocument();

    // Refresh current page
    fireEvent.click(screen.getByRole('button', { name: /refresh logs/i }));
    expect(await screen.findByText('Task completed (refreshed)')).toBeInTheDocument();
  });

  it('renders verification assertion URL and PASSED status separately without Markdown corruption', async () => {
    const taskWithAssertions: TaskRun = {
      ...sampleTask,
      verifications: [
        {
          id: 'ver-1',
          label: 'The browser successfully loads https://www.wikipedia.org.',
          type: 'assertion',
          status: 'passed',
          detail: 'Verified by Playwright execution & structured data checks',
          timestamp: '2026-12-26T17:30:00Z',
        },
        {
          id: 'ver-2',
          label: 'Loaded [https://www.wikipedia.org](https://www.wikipedia.org) cleanly.',
          type: 'assertion',
          status: 'passed',
          detail: 'Verified',
          timestamp: '2026-12-26T17:30:01Z',
        },
      ],
    };
    setupConnected(taskWithAssertions);
    vi.spyOn(apiClient, 'getTaskLogs').mockResolvedValue({
      taskId: 'task-logs-1',
      limit: 20,
      offset: 0,
      total: 0,
      hasMore: false,
      logs: [],
    });

    render(
      <OperatorProvider>
        <ExecutionVerificationView />
      </OperatorProvider>
    );

    expect(
      await screen.findByText('The browser successfully loads https://www.wikipedia.org.')
    ).toBeInTheDocument();
    expect(
      screen.getByText('Loaded https://www.wikipedia.org cleanly.')
    ).toBeInTheDocument();
    expect(screen.queryByText(/wikipedia\.org\.PASSED/i)).not.toBeInTheDocument();
    expect(screen.getAllByText('PASSED')).toHaveLength(2);
  });
});
