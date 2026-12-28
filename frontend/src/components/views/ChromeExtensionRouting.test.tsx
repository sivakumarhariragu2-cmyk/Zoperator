import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { OperatorProvider } from '../../context/OperatorContext';
import { apiClient } from '../../services/api';
import type { TaskRun } from '../../types/zoperator';
import { DashboardView } from './DashboardView';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('Chrome Extension Engine Routing UI', () => {
  it('sends browser_engine="chrome_extension" when Chrome Extension engine is selected', async () => {
    vi.spyOn(apiClient, 'checkHealth').mockResolvedValue({
      status: 'connected',
      backendVersion: '0.1.0',
      activeWorkers: 0,
      browserPoolAvailable: 1,
      lastCheckedAt: '2026-12-28T14:00:00Z',
    });
    vi.spyOn(apiClient, 'listTasks').mockResolvedValue([]);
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
    vi.spyOn(apiClient, 'getExtensionStatus').mockResolvedValue({
      connected: true,
      extensionId: 'ext-test-123',
      activeTabUrl: 'https://www.amazon.in/',
    });

    const createdTask: TaskRun = {
      id: 'task-ext-ui-1',
      prompt: 'Open amazon.in and search for shoes',
      mode: 'autonomous',
      browserEngine: 'chrome_extension',
      status: 'queued',
      createdAt: '2026-12-28T14:00:00Z',
      steps: [],
      verifications: [],
    };
    const createSpy = vi.spyOn(apiClient, 'createTask').mockResolvedValue(createdTask);
    const runSpy = vi.spyOn(apiClient, 'runTask').mockResolvedValue({
      ...createdTask,
      status: 'completed',
    });

    render(
      <OperatorProvider>
        <DashboardView />
      </OperatorProvider>
    );

    const extBtn = await screen.findByRole('button', { name: 'Chrome Extension' });
    fireEvent.click(extBtn);

    expect(await screen.findByText('EXTENSION CONNECTED')).toBeInTheDocument();

    const input = screen.getByLabelText('Natural-language task command');
    fireEvent.change(input, { target: { value: 'Open amazon.in and search for shoes' } });
    fireEvent.click(screen.getByRole('button', { name: /Start Task/i }));

    await waitFor(() => {
      expect(createSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          prompt: 'Open amazon.in and search for shoes',
          mode: 'autonomous',
          browser_engine: 'chrome_extension',
        })
      );
    });
    expect(runSpy).toHaveBeenCalledWith('task-ext-ui-1');
  });
});
