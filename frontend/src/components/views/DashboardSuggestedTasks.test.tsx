import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { OperatorProvider } from '../../context/OperatorContext';
import { apiClient } from '../../services/api';
import type { WorkflowTemplate } from '../../types/zoperator';
import { DashboardView } from './DashboardView';
import { WorkflowsView } from './WorkflowsView';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function setupInMemoryWorkflowApi(initial: WorkflowTemplate[] = []) {
  const store: WorkflowTemplate[] = [...initial];

  vi.spyOn(apiClient, 'checkHealth').mockResolvedValue({
    status: 'connected',
    backendVersion: '0.1.0',
    activeWorkers: 0,
    browserPoolAvailable: 1,
    lastCheckedAt: '2026-12-25T13:30:00Z',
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
  vi.spyOn(apiClient, 'listWorkflows').mockImplementation(async () => [...store]);
  vi.spyOn(apiClient, 'createWorkflow').mockImplementation(async (input) => {
    const created: WorkflowTemplate = {
      id: `wf-${store.length + 1}`,
      name: input.name,
      description: input.description ?? '',
      category: input.category ?? 'Operations',
      schedule: input.schedule ?? 'On-Demand',
      estimatedDuration: input.estimatedDuration ?? '~45s',
      promptTemplate: input.promptTemplate,
      steps: input.steps ?? [],
      runCount: 0,
    };
    store.unshift(created);
    return created;
  });
  vi.spyOn(apiClient, 'deleteWorkflow').mockImplementation(async (id) => {
    const idx = store.findIndex((w) => w.id === id);
    if (idx >= 0) store.splice(idx, 1);
  });

  return store;
}

describe('Dashboard Suggested Tasks from User Workflows', () => {
  it('shows empty state with no hardcoded tasks, syncs created workflows, persists across refresh, and updates on delete', async () => {
    setupInMemoryWorkflowApi();

    const { unmount } = render(
      <OperatorProvider>
        <div>
          <DashboardView />
          <WorkflowsView />
        </div>
      </OperatorProvider>
    );

    // 1. Empty state and no hardcoded demo suggestions
    expect(
      await screen.findByText(/No saved workflows yet\. Create a workflow/i)
    ).toBeInTheDocument();
    expect(screen.queryByText('Competitive Pricing Audit')).not.toBeInTheDocument();
    expect(screen.queryByText('Checkout Flow Verification')).not.toBeInTheDocument();

    // 2. Create Workflow 1 -> appears in Suggested tasks
    fireEvent.click(screen.getAllByRole('button', { name: /create workflow/i })[0]);
    fireEvent.change(screen.getByPlaceholderText(/Flipkart Top 5 Product Search/i), {
      target: { value: 'Workflow One' },
    });
    fireEvent.change(screen.getByPlaceholderText(/Use \{\{param\}\} placeholders/i), {
      target: { value: 'Open example.com and extract heading.' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^save workflow$/i }));

    await waitFor(() => {
      expect(screen.getAllByText('Workflow One').length).toBeGreaterThanOrEqual(2);
    });

    // 3. Create Workflow 2 -> both appear
    fireEvent.click(screen.getAllByRole('button', { name: /create workflow/i })[0]);
    fireEvent.change(screen.getByPlaceholderText(/Flipkart Top 5 Product Search/i), {
      target: { value: 'Workflow Two' },
    });
    fireEvent.change(screen.getByPlaceholderText(/Use \{\{param\}\} placeholders/i), {
      target: { value: 'Open wikipedia.org and summarize AI.' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^save workflow$/i }));

    await waitFor(() => {
      expect(screen.getAllByText('Workflow One').length).toBeGreaterThanOrEqual(2);
      expect(screen.getAllByText('Workflow Two').length).toBeGreaterThanOrEqual(2);
    });

    // 4. Simulate page refresh (unmount & remount) -> both remain from backend listWorkflows
    unmount();
    render(
      <OperatorProvider>
        <div>
          <DashboardView />
          <WorkflowsView />
        </div>
      </OperatorProvider>
    );

    expect(await screen.findByText('2 saved')).toBeInTheDocument();
    expect(screen.getAllByText('Workflow One').length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText('Workflow Two').length).toBeGreaterThanOrEqual(2);

    // 5. Delete Workflow One -> disappears from Suggested tasks, Workflow Two remains
    fireEvent.click(screen.getByRole('button', { name: /delete workflow one/i }));
    fireEvent.click(screen.getByRole('button', { name: /confirm delete/i }));

    await waitFor(() => {
      expect(screen.queryByText('Workflow One')).not.toBeInTheDocument();
    });
    expect(screen.getByText('1 saved')).toBeInTheDocument();
    expect(screen.getAllByText('Workflow Two').length).toBeGreaterThanOrEqual(2);
  }, 15000);
});
