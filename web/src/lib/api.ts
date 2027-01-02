import type {
  FacetsResponse,
  ForgetResponse,
  HealthResponse,
  ListResponse,
  MemoryEntry,
  RecallResponse,
  RememberResponse,
  ReviseResponse,
  SortOption,
  StatusFilter,
} from './types';

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

export class AuthError extends ApiError {
  constructor(message = 'unauthorized') {
    super(401, message);
    this.name = 'AuthError';
  }
}

export class EmbedderUnavailableError extends ApiError {
  constructor(message = 'embedder unavailable') {
    super(503, message);
    this.name = 'EmbedderUnavailableError';
  }
}

export interface ApiClientOptions {
  getApiKey: () => string;
  onUnauthorized?: () => void;
  fetchImpl?: typeof fetch;
}

export interface ListParams {
  limit: number;
  offset: number;
  sort: SortOption;
  q?: string;
  status: StatusFilter;
  kind?: string;
  project?: string;
  tags?: string[];
  source_agent?: string;
  source_host?: string;
  source_os?: string;
  since?: string;
}

export interface RecallParams {
  query: string;
  limit: number;
  offset?: number;
  status: StatusFilter;
  kind?: string;
  project?: string;
  tags?: string[];
  source_agent?: string;
  source_host?: string;
  source_os?: string;
  since?: string;
}

export interface RememberParams {
  claim: string;
  rationale?: string | null;
  kind: string;
  project?: string | null;
  tags: string[];
  source_agent?: string | null;
}

export interface ReviseParams {
  id: number;
  claim?: string;
  rationale?: string | null;
  project?: string | null;
  tags?: string[];
  status?: 'active' | 'superseded' | 'rejected';
  source_agent?: string | null;
}

export function createApiClient(opts: ApiClientOptions) {
  const f = opts.fetchImpl ?? fetch;

  async function request<T>(
    path: string,
    init: {
      method?: string;
      body?: unknown;
      signal?: AbortSignal;
      apiKeyOverride?: string;
      skipAuthCallback?: boolean;
    } = {},
  ): Promise<T> {
    const key = init.apiKeyOverride !== undefined ? init.apiKeyOverride : opts.getApiKey();
    const headers: Record<string, string> = {};
    if (key) headers.Authorization = `Bearer ${key}`;
    if (init.body !== undefined) headers['Content-Type'] = 'application/json';

    const res = await f(path, {
      method: init.method ?? 'GET',
      headers,
      body: init.body !== undefined ? JSON.stringify(init.body) : undefined,
      signal: init.signal,
    });

    if (res.status === 401) {
      if (!init.skipAuthCallback) {
        opts.onUnauthorized?.();
      }
      throw new AuthError();
    }

    if (res.status === 503) {
      const data = await res.json().catch(() => ({}));
      throw new EmbedderUnavailableError(
        typeof data?.error === 'string' ? data.error : 'embedder unavailable',
      );
    }

    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new ApiError(
        res.status,
        typeof data?.error === 'string' ? data.error : `HTTP ${res.status}`,
      );
    }

    return (await res.json()) as T;
  }

  return {
    health: (signal?: AbortSignal) =>
      request<HealthResponse>('/health', { signal, skipAuthCallback: true }),

    facets: (opts2?: { signal?: AbortSignal; apiKeyOverride?: string; skipAuthCallback?: boolean }) =>
      request<FacetsResponse>('/api/facets', opts2),

    list: (params: ListParams, signal?: AbortSignal) =>
      request<ListResponse>('/api/list', { method: 'POST', body: params, signal }),

    recall: (params: RecallParams, signal?: AbortSignal) =>
      request<RecallResponse>('/api/recall', { method: 'POST', body: params, signal }),

    getEntry: (id: number, includeChain = true, signal?: AbortSignal) =>
      request<MemoryEntry>(`/api/entry/${id}${includeChain ? '?chain=1' : ''}`, { signal }),

    remember: (params: RememberParams) =>
      request<RememberResponse>('/api/remember', { method: 'POST', body: params }),

    revise: (params: ReviseParams) =>
      request<ReviseResponse>('/api/revise', { method: 'POST', body: params }),

    forget: (id: number) =>
      request<ForgetResponse>('/api/forget', { method: 'POST', body: { id } }),
  };
}

export type ApiClient = ReturnType<typeof createApiClient>;
