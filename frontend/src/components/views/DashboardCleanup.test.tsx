import '@testing-library/jest-dom/vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { OperatorProvider } from '../../context/OperatorContext';
import { apiClient } from '../../services/api';
import { AppShell } from '../layout/AppShell';
import { BrowserControlView } from './BrowserControlView';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function stubBaseApis() {
  vi.spyOn(apiClient, 'checkHealth').mockResolvedValue({
    status: 'connected',
    backendVersion: '0.1.0',
    activeWorkers: 0,
    browserPoolAvailable: 1,
    lastCheckedAt: '2026-12-28T22:00:00Z',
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
  vi.spyOn(apiClient, 'getBrowserEngines').mockResolvedValue([
    { engine: 'chromium', displayName: 'Chromium', available: true },
    { engine: 'firefox', displayName: 'Firefox', available: false },
    { engine: 'webkit', displayName: 'WebKit', available: false },
    { engine: 'msedge', displayName: 'Microsoft Edge', available: false },
  ]);
}

describe('Dashboard Cleanup', () => {
  it('removes Cross-Website Intelligence from AppShell navigation', async () => {
    stubBaseApis();
    render(
      <OperatorProvider>
        <AppShell>
          <div>Content</div>
        </AppShell>
      </OperatorProvider>
    );

    expect((await screen.findAllByText('Dashboard')).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText('Cross-Website Intelligence')).not.toBeInTheDocument();
  });

  it('shows only Chromium in Browser Control and removes Firefox, WebKit, and Microsoft Edge', async () => {
    stubBaseApis();
    render(
      <OperatorProvider>
        <BrowserControlView />
      </OperatorProvider>
    );

    expect(await screen.findByText('Chromium (Default)')).toBeInTheDocument();
    expect(screen.queryByText(/Firefox/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/WebKit/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Microsoft Edge/i)).not.toBeInTheDocument();
  });
});
