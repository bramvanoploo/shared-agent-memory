import { clsx, type ClassValue } from 'clsx';
import { twMerge } from 'tailwind-merge';
import type { MemoryEntry, SortOption } from './types';

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function statusVariant(status: MemoryEntry['status']): 'success' | 'warning' | 'destructive' {
  if (status === 'active') return 'success';
  if (status === 'superseded') return 'warning';
  return 'destructive';
}

export interface SortOptionDef {
  value: SortOption;
  label: string;
  compare: (a: MemoryEntry, b: MemoryEntry) => number;
}

const lower = (v: string | null | undefined) => (v ?? '').toLowerCase();
const byIdDesc = (a: MemoryEntry, b: MemoryEntry) => b.id - a.id;
const byIdAsc = (a: MemoryEntry, b: MemoryEntry) => a.id - b.id;

export const SORT_OPTIONS: SortOptionDef[] = [
  {
    value: 'relevance',
    label: 'Relevance',
    compare: (a, b) => (b.score ?? 0) - (a.score ?? 0) || byIdAsc(a, b),
  },
  {
    value: 'created_desc',
    label: 'Newest first',
    compare: (a, b) => lower(b.created_at).localeCompare(lower(a.created_at)) || byIdDesc(a, b),
  },
  {
    value: 'created_asc',
    label: 'Oldest first',
    compare: (a, b) => lower(a.created_at).localeCompare(lower(b.created_at)) || byIdAsc(a, b),
  },
  {
    value: 'updated_desc',
    label: 'Recently updated',
    compare: (a, b) => lower(b.updated_at).localeCompare(lower(a.updated_at)) || byIdDesc(a, b),
  },
  {
    value: 'updated_asc',
    label: 'Least recently updated',
    compare: (a, b) => lower(a.updated_at).localeCompare(lower(b.updated_at)) || byIdAsc(a, b),
  },
  {
    value: 'kind_asc',
    label: 'Kind (A–Z)',
    compare: (a, b) => lower(a.kind).localeCompare(lower(b.kind)) || byIdDesc(a, b),
  },
  {
    value: 'project_asc',
    label: 'Project (A–Z)',
    compare: (a, b) => {
      const pa = a.project ? 0 : 1;
      const pb = b.project ? 0 : 1;
      if (pa !== pb) return pa - pb;
      return lower(a.project).localeCompare(lower(b.project)) || byIdDesc(a, b);
    },
  },
  { value: 'id_desc', label: 'ID (high → low)', compare: byIdDesc },
  { value: 'id_asc', label: 'ID (low → high)', compare: byIdAsc },
];

export function compareEntries(a: MemoryEntry, b: MemoryEntry, sort: SortOption): number {
  const option = SORT_OPTIONS.find((o) => o.value === sort);
  return (option ?? SORT_OPTIONS[0]).compare(a, b);
}

export function formatDateShort(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
  return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export function sincePresetToIso(preset: string): string | undefined {
  const msMap: Record<string, number> = {
    '24h': 86_400_000,
    '7d': 7 * 86_400_000,
    '30d': 30 * 86_400_000,
    '90d': 90 * 86_400_000,
  };
  const delta = msMap[preset];
  if (!delta) return undefined;
  return new Date(Date.now() - delta).toISOString();
}
