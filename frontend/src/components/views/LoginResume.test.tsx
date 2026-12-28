import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { OperatorProvider } from '../../context/OperatorContext';
import { apiClient } from '../../services/api';
import type { BrowserSessionScreenshot, TaskRun } from '../../types/zoperator';
import { ExecutionVerificationView } from './ExecutionVerificationView';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const loginPausedTask: TaskRun = {
  id: 'task-login-1',
  prompt: 'Open portal.example.com and extract dashboard',
  mode: 'autonomous',
  status: 'login_required',
  createdAt: '2026-12-28T10:00:00Z',
  sessionId: 'sess-login-1',
  pendingApprovalStep: 1,
  errorMessage: "Login Required: website requires sign-in authentication at 'https://portal.example.com/signin'.",
  steps: [
    {
      id: 'step-1',
      index: 1,
      action: 'navigate',
      target: 'https://portal.example.com/dashboard',
      status: 'login_required',
      timestamp: '2026-12-28T10:00:02Z',
      note: 'Login Required at signin page',
    },
  ],
  verifications: [],
};

const sampleScreenshot: BrowserSessionScreenshot = {
  sessionId: 'sess-login-1',
  imageBase64: 'AAAA',
  mimeType: 'image/png',
  currentUrl: 'https://portal.example.com/signin',
  pageTitle: 'Sign in',
  capturedAt: '2026-12-28T10:00:03Z',
};

function setupConnected(task: TaskRun = loginPausedTask) {
  vi.spyOn(apiClient, 'checkHealth').mockResolvedValue({
    status: 'connected',
    backendVersion: '0.1.0',
    activeWorkers: 0,
    browserPoolAvailable: 1,
    lastCheckedAt: '2026-12-28T10:00:00Z',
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
  vi.spyOn(apiClient, 'getTaskLogs').mockResolvedValue({
    taskId: task.id,
    limit: 20,
    offset: 0,
    total: 0,
    hasMore: false,
    logs: [],
  });
}

describe('Login Required & Auto-Resume UI', () => {
  it('shows Login Required banner, forwards input without retaining it, and surfaces failed login', async () => {
    setupConnected();
    vi.spyOn(apiClient, 'screenshotSession').mockResolvedValue(sampleScreenshot);
    const interactSpy = vi
      .spyOn(apiClient, 'interactSession')
      .mockResolvedValue(sampleScreenshot);
    vi.spyOn(apiClient, 'checkTaskAuthStatus').mockResolvedValue({
      authenticated: false,
      resumed: false,
      message: 'Incorrect password',
      currentUrl: 'https://portal.example.com/signin',
      task: {
        ...loginPausedTask,
        errorMessage: 'Incorrect password',
      },
    });

    render(
      <OperatorProvider>
        <ExecutionVerificationView />
      </OperatorProvider>
    );

    expect(await screen.findByText(/Login Required \(Step 1\)/i)).toBeInTheDocument();
    expect(await screen.findByAltText('Interactive browser login session')).toBeInTheDocument();

    const input = screen.getByPlaceholderText(/Type email, username, password, or OTP/i) as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'secret-pass' } });
    fireEvent.click(screen.getByRole('button', { name: /Send Text/i }));

    await waitFor(() => {
      expect(interactSpy).toHaveBeenCalledWith('sess-login-1', {
        action: 'type',
        text: 'secret-pass',
      });
    });
    expect(input.value).toBe('');

    fireEvent.click(screen.getByRole('button', { name: /Check Login & Resume/i }));
    expect(await screen.findByText('Incorrect password')).toBeInTheDocument();
  });

  it('automatically updates task to completed when Check Login & Resume succeeds', async () => {
    const completedTask: TaskRun = {
      ...loginPausedTask,
      status: 'completed',
      pendingApprovalStep: null,
      errorMessage: undefined,
    };
    setupConnected();
    vi.spyOn(apiClient, 'listTasks')
      .mockResolvedValueOnce([loginPausedTask])
      .mockResolvedValue([completedTask]);
    vi.spyOn(apiClient, 'screenshotSession').mockResolvedValue(sampleScreenshot);
    vi.spyOn(apiClient, 'checkTaskAuthStatus').mockResolvedValue({
      authenticated: true,
      resumed: true,
      message: 'Authentication verified and task resumed.',
      currentUrl: 'https://portal.example.com/dashboard',
      task: completedTask,
    });

    render(
      <OperatorProvider>
        <ExecutionVerificationView />
      </OperatorProvider>
    );

    const resumeBtn = await screen.findByRole('button', { name: /Check Login & Resume/i });
    fireEvent.click(resumeBtn);

    await waitFor(() => {
      expect(screen.queryByText(/Login Required \(Step 1\)/i)).not.toBeInTheDocument();
    });
    expect(screen.getByText('COMPLETED')).toBeInTheDocument();
  });
});
