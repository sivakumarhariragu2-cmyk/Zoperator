import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, ZOperatorApiClient, resolveDefaultEndpoints } from './api';

describe('ZOperatorApiClient HTTP 204 & empty-body handling', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('resolves deleteTask cleanly on HTTP 204 No Content without calling response.json()', async () => {
    const jsonSpy = vi.fn(() => {
      throw new SyntaxError('Unexpected end of JSON input');
    });
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 204,
      statusText: 'No Content',
      json: jsonSpy,
      text: vi.fn().mockResolvedValue(''),
    });
    vi.stubGlobal('fetch', fetchMock);

    const client = new ZOperatorApiClient('http://127.0.0.1:8000', 'ws://127.0.0.1:8000');
    await expect(client.deleteTask('task-123')).resolves.toBeUndefined();
    expect(jsonSpy).not.toHaveBeenCalled();
    expect(fetchMock).toHaveBeenCalledWith(
      'http://127.0.0.1:8000/api/tasks/task-123',
      expect.objectContaining({ method: 'DELETE' })
    );
  });

  it('preserves ApiError handling on non-2xx delete responses', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: false,
      status: 404,
      statusText: 'Not Found',
      json: vi.fn().mockResolvedValue({ detail: 'Task not found' }),
    });
    vi.stubGlobal('fetch', fetchMock);

    const client = new ZOperatorApiClient('http://127.0.0.1:8000', 'ws://127.0.0.1:8000');
    await expect(client.deleteTask('task-missing')).rejects.toMatchObject({
      name: 'ApiError',
      status: 404,
      detail: 'Task not found',
    } satisfies Partial<ApiError>);
  });

  it('calls POST /api/tasks/{id}/replay and returns TaskReplayResult', async () => {
    const mockReplay = {
      replayTaskId: 'task-replay-1',
      parentTaskId: 'task-orig-1',
      status: 'completed',
      task: {
        id: 'task-replay-1',
        parentTaskId: 'task-orig-1',
        prompt: 'Open example.com',
        mode: 'autonomous',
        status: 'completed',
        createdAt: '2026-12-26T13:45:00Z',
        steps: [],
        verifications: [],
      },
    };
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      statusText: 'OK',
      text: vi.fn().mockResolvedValue(JSON.stringify(mockReplay)),
      json: vi.fn().mockResolvedValue(mockReplay),
    });
    vi.stubGlobal('fetch', fetchMock);

    const client = new ZOperatorApiClient('http://127.0.0.1:8001', 'ws://127.0.0.1:8001');
    const result = await client.replayTask('task-orig-1');
    expect(result.replayTaskId).toBe('task-replay-1');
    expect(result.parentTaskId).toBe('task-orig-1');
    expect(fetchMock).toHaveBeenCalledWith(
      'http://127.0.0.1:8001/api/tasks/task-orig-1/replay',
      expect.objectContaining({ method: 'POST' })
    );
  });

  it('calls POST /api/tasks/{id}/steps/{stepNumber}/replay and returns TaskReplayResult', async () => {
    const mockStepReplay = {
      replayTaskId: 'task-step-replay-2',
      parentTaskId: 'task-orig-1',
      status: 'completed',
      task: {
        id: 'task-step-replay-2',
        parentTaskId: 'task-orig-1',
        prompt: 'Open example.com and extract heading',
        mode: 'autonomous',
        status: 'completed',
        createdAt: '2026-12-26T13:52:00Z',
        steps: [],
        verifications: [],
      },
    };
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      statusText: 'OK',
      text: vi.fn().mockResolvedValue(JSON.stringify(mockStepReplay)),
    });
    vi.stubGlobal('fetch', fetchMock);

    const client = new ZOperatorApiClient('http://127.0.0.1:8001', 'ws://127.0.0.1:8001');
    const result = await client.replayTaskStep('task-orig-1', 2);
    expect(result.replayTaskId).toBe('task-step-replay-2');
    expect(result.parentTaskId).toBe('task-orig-1');
    expect(fetchMock).toHaveBeenCalledWith(
      'http://127.0.0.1:8001/api/tasks/task-orig-1/steps/2/replay',
      expect.objectContaining({ method: 'POST' })
    );
  });

  it('calls GET /api/tasks/{id}/logs with limit and offset', async () => {
    const mockLogs = {
      taskId: 'task-1',
      limit: 20,
      offset: 10,
      total: 12,
      hasMore: false,
      logs: [
        {
          id: 'log-1',
          level: 'INFO',
          source: 'orchestrator',
          message: 'Step completed',
          stepNumber: 2,
          metadata: { action: 'click' },
          createdAt: '2026-12-26T13:55:00Z',
        },
      ],
    };
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      statusText: 'OK',
      text: vi.fn().mockResolvedValue(JSON.stringify(mockLogs)),
    });
    vi.stubGlobal('fetch', fetchMock);

    const client = new ZOperatorApiClient('http://127.0.0.1:8001', 'ws://127.0.0.1:8001');
    const result = await client.getTaskLogs('task-1', 20, 10);
    expect(result.total).toBe(12);
    expect(result.logs[0].stepNumber).toBe(2);
    expect(fetchMock).toHaveBeenCalledWith(
      'http://127.0.0.1:8001/api/tasks/task-1/logs?limit=20&offset=10',
      expect.any(Object)
    );
  });

  it('surfaces clear 408 timeout error when runTask aborts after timeout', async () => {
    const fetchMock = vi.fn().mockRejectedValue(new DOMException('Aborted', 'AbortError'));
    vi.stubGlobal('fetch', fetchMock);

    const client = new ZOperatorApiClient('http://127.0.0.1:8001', 'ws://127.0.0.1:8001');
    await expect(client.runTask('task-cw-1')).rejects.toMatchObject({
      name: 'ApiError',
      status: 408,
      message: 'Request timed out after 120s',
    });
  });

  it('prefers Electron desktop bridge endpoints when window.zoperatorDesktop is present', () => {
    vi.stubGlobal('window', {
      zoperatorDesktop: {
        isDesktop: true,
        apiBaseUrl: 'https://zoperator-backend.onrender.com/',
        wsBaseUrl: 'wss://zoperator-backend.onrender.com/',
      },
    });

    expect(resolveDefaultEndpoints()).toEqual({
      apiBaseUrl: 'https://zoperator-backend.onrender.com',
      wsBaseUrl: 'wss://zoperator-backend.onrender.com',
    });
  });

  it('derives wss:// endpoint when desktop bridge omits wsBaseUrl', () => {
    vi.stubGlobal('window', {
      zoperatorDesktop: {
        isDesktop: true,
        apiBaseUrl: 'https://zoperator-backend.onrender.com',
      },
    });

    expect(resolveDefaultEndpoints()).toEqual({
      apiBaseUrl: 'https://zoperator-backend.onrender.com',
      wsBaseUrl: 'wss://zoperator-backend.onrender.com',
    });
  });
});
