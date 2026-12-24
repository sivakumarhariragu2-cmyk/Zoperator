import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, ZOperatorApiClient } from './api';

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
});
