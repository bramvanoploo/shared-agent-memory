import { describe, expect, it, vi } from 'vitest';
import {
  ApiError,
  AuthError,
  createApiClient,
  EmbedderUnavailableError,
} from './api';

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('createApiClient', () => {
  it('parses /health auth_required without triggering auth callback', async () => {
    const onUnauthorized = vi.fn();
    const fetchImpl = vi.fn().mockResolvedValue(
      jsonResponse({ ok: true, entries: 5, auth_required: true }),
    );
    const api = createApiClient({ getApiKey: () => '', onUnauthorized, fetchImpl });
    const res = await api.health();
    expect(res).toEqual({ ok: true, entries: 5, auth_required: true });
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it('attaches Authorization Bearer header when apiKey is set', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse({ results: [], next_cursor: null, total: 0 }));
    const api = createApiClient({ getApiKey: () => 'secret-123', fetchImpl });
    await api.list({ limit: 25, offset: 0, sort: 'created_desc', status: 'active' });
    const [, init] = fetchImpl.mock.calls[0] as [string, RequestInit];
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer secret-123');
    expect((init.headers as Record<string, string>)['Content-Type']).toBe('application/json');
  });

  it('calls onUnauthorized and throws AuthError on 401', async () => {
    const onUnauthorized = vi.fn();
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse({ error: 'unauthorized' }, 401));
    const api = createApiClient({ getApiKey: () => 'stale', onUnauthorized, fetchImpl });
    await expect(api.facets()).rejects.toBeInstanceOf(AuthError);
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it('skips onUnauthorized when skipAuthCallback is true', async () => {
    const onUnauthorized = vi.fn();
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse({ error: 'unauthorized' }, 401));
    const api = createApiClient({ getApiKey: () => '', onUnauthorized, fetchImpl });
    await expect(
      api.facets({ apiKeyOverride: 'wrong', skipAuthCallback: true }),
    ).rejects.toBeInstanceOf(AuthError);
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it('forwards offset to /api/recall', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse({ results: [] }));
    const api = createApiClient({ getApiKey: () => '', fetchImpl });
    await api.recall({ query: 'ram', limit: 50, offset: 50, status: 'active' });
    const [path, init] = fetchImpl.mock.calls[0] as [string, RequestInit];
    expect(path).toBe('/api/recall');
    expect(JSON.parse(init.body as string)).toMatchObject({
      query: 'ram',
      limit: 50,
      offset: 50,
    });
  });

  it('throws EmbedderUnavailableError on 503', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse({ error: 'embedder unavailable' }, 503));
    const api = createApiClient({ getApiKey: () => '', fetchImpl });
    await expect(
      api.recall({ query: 'ram', limit: 20, status: 'active' }),
    ).rejects.toBeInstanceOf(EmbedderUnavailableError);
  });

  it('throws ApiError with server message on 400', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse({ error: 'bad claim' }, 400));
    const api = createApiClient({ getApiKey: () => '', fetchImpl });
    await expect(
      api.remember({ claim: '', kind: 'decision', tags: [] }),
    ).rejects.toEqual(expect.objectContaining({ status: 400, message: 'bad claim' }));
    try {
      await api.remember({ claim: '', kind: 'decision', tags: [] });
    } catch (err) {
      expect(err).toBeInstanceOf(ApiError);
    }
  });
});
