import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { OperatorProvider } from '../../context/OperatorContext';
import { apiClient } from '../../services/api';
import type { BrowserSession } from '../../types/zoperator';
import { BrowserControlView } from './BrowserControlView';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('BrowserControlView', () => {
  it('keeps DOM inspection results visible across session polling and clears only on stop', async () => {
    const activeSession: BrowserSession = {
      id: 'sess-yt-1',
      label: 'Managed Chromium Session',
      engine: 'Chromium',
      status: 'active',
      currentUrl: 'https://www.youtube.com/',
      pageTitle: 'YouTube',
      viewport: '1440x900',
      createdAt: '2026-12-23T15:00:00Z',
      lastHeartbeat: '2026-12-23T15:00:10Z',
      domSummary: null,
    };

    const inspectedSession: BrowserSession = {
      ...activeSession,
      domSummary: {
        title: 'YouTube',
        url: 'https://www.youtube.com/',
        headings: 1,
        links: 26,
        inputs: 1,
        buttons: 14,
        tables: 0,
      },
    };

    const stoppedSession: BrowserSession = {
      ...activeSession,
      status: 'terminated',
    };

    vi.spyOn(apiClient, 'checkHealth').mockResolvedValue({
      status: 'connected',
      backendVersion: '0.1.0',
      activeWorkers: 0,
      browserPoolAvailable: 1,
      lastCheckedAt: '2026-12-23T15:00:10Z',
    });
    vi.spyOn(apiClient, 'listTasks').mockResolvedValue([]);
    vi.spyOn(apiClient, 'listWorkflows').mockResolvedValue([]);
    const listSessionsSpy = vi
      .spyOn(apiClient, 'listSessions')
      .mockResolvedValue([activeSession]);
    const inspectSpy = vi
      .spyOn(apiClient, 'inspectSession')
      .mockResolvedValue(inspectedSession);
    const stopSpy = vi
      .spyOn(apiClient, 'stopSession')
      .mockResolvedValue(stoppedSession);

    const { rerender } = render(
      <OperatorProvider>
        <BrowserControlView />
      </OperatorProvider>
    );

    // Wait for initial backend sync to render active session
    await screen.findAllByText('sess-yt-1');

    // Click Inspect
    fireEvent.click(screen.getByRole('button', { name: /^inspect$/i }));

    await waitFor(() => {
      expect(inspectSpy).toHaveBeenCalledWith('sess-yt-1');
    });

    // Verify DOM Inspection panel displays all metrics
    expect(await screen.findByText('26')).toBeInTheDocument();
    expect(screen.getByText('14')).toBeInTheDocument();
    expect(screen.getByText('DOM Inspection')).toBeInTheDocument();

    // Simulate backend polling (listSessions returns session WITHOUT domSummary) + re-render
    fireEvent.click(screen.getByRole('button', { name: /refresh history/i }));
    await waitFor(() => {
      expect(listSessionsSpy).toHaveBeenCalledTimes(2);
    });

    rerender(
      <OperatorProvider>
        <BrowserControlView />
      </OperatorProvider>
    );

    // Inspection results MUST remain visible after polling & re-render
    expect(screen.getByText('26')).toBeInTheDocument();
    expect(screen.getByText('14')).toBeInTheDocument();

    // Stop the session -> moves to Session History and clears active inspection panel
    fireEvent.click(screen.getByRole('button', { name: /^stop$/i }));
    await waitFor(() => {
      expect(stopSpy).toHaveBeenCalledWith('sess-yt-1');
    });

    expect(await screen.findByText('No active browser sessions')).toBeInTheDocument();
    expect(screen.getByText('Session History (1)')).toBeInTheDocument();
  });
});
