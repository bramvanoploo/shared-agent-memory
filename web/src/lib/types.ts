export type EntryStatus = 'active' | 'superseded' | 'rejected';

export type StatusFilter = EntryStatus | 'all';

export type SearchMode = 'hybrid' | 'keyword';

export type SortOption =
  | 'created_desc'
  | 'created_asc'
  | 'updated_desc'
  | 'updated_asc'
  | 'kind_asc'
  | 'project_asc'
  | 'id_desc'
  | 'id_asc'
  | 'relevance';

export interface MemoryEntry {
  id: number;
  kind: string;
  claim: string;
  rationale: string | null;
  status: EntryStatus;
  supersedes_id: number | null;
  tags: string[];
  source_agent: string | null;
  source_session: string | null;
  source_ref: string | null;
  source_host: string | null;
  source_os: string | null;
  source_os_version: string | null;
  project: string | null;
  created_at: string;
  updated_at: string;
  score?: number;
  chain?: MemoryEntry[];
}

export interface FacetBucket {
  value: string;
  count: number;
}

export interface FacetsResponse {
  total: number;
  by_status: Record<string, number>;
  kinds: FacetBucket[];
  projects: FacetBucket[];
  agents: FacetBucket[];
  hosts: FacetBucket[];
  os: FacetBucket[];
  tags: FacetBucket[];
}

export interface HealthResponse {
  ok: boolean;
  entries: number;
  auth_required: boolean;
}

export interface ListResponse {
  results: MemoryEntry[];
  next_cursor: { created_at: string; id: number } | null;
  total: number;
}

export interface RecallResponse {
  results: MemoryEntry[];
}

export interface SimilarHint {
  id: number;
  claim: string;
  distance: number;
}

export interface RememberResponse {
  id: number;
  status: EntryStatus;
  deduplicated: boolean;
  similar?: SimilarHint[];
}

export interface ReviseResponse {
  id: number;
  status: EntryStatus;
  deduplicated: boolean;
  created: boolean;
}

export interface ForgetResponse {
  forgotten: boolean;
}

export interface ToastMessage {
  id: number;
  title: string;
  description?: string;
  variant: 'default' | 'success' | 'warning' | 'destructive';
  action?: {
    label: string;
    onClick: () => void;
  };
}
