import { describe, expect, it } from 'vitest';
import {
  buildReviseSchema,
  contentChanges,
  createEntrySchema,
  isContentRevision,
  parseErrors,
  MAX_CLAIM_CHARS,
  MAX_KIND_CHARS,
  MAX_META_CHARS,
  MAX_QUERY_CHARS,
  MAX_RATIONALE_CHARS,
  MAX_TAG_CHARS,
  MAX_TAGS,
  searchQuerySchema,
  validateTag,
} from './validation';

describe('validateTag', () => {
  it('accepts valid trimmed tags', () => {
    expect(validateTag('  docker  ', [])).toEqual({ ok: true, value: 'docker' });
  });

  it('rejects empty or whitespace-only tags', () => {
    expect(validateTag('', []).ok).toBe(false);
    expect(validateTag('   ', []).ok).toBe(false);
  });

  it('rejects tags longer than MAX_TAG_CHARS', () => {
    const res = validateTag('a'.repeat(MAX_TAG_CHARS + 1), []);
    expect(res.ok).toBe(false);
    if (!res.ok) expect(res.error).toContain(String(MAX_TAG_CHARS));
    expect(validateTag('a'.repeat(MAX_TAG_CHARS), []).ok).toBe(true);
  });

  it('rejects duplicate tags', () => {
    const res = validateTag('docker', ['docker']);
    expect(res.ok).toBe(false);
    if (!res.ok) expect(res.error).toContain('already added');
  });

  it('rejects adding past MAX_TAGS', () => {
    const existing = Array.from({ length: MAX_TAGS }, (_, i) => `t${i}`);
    const res = validateTag('overflow', existing);
    expect(res.ok).toBe(false);
    if (!res.ok) expect(res.error).toContain(String(MAX_TAGS));
  });
});

describe('createEntrySchema', () => {
  it('accepts a valid payload and trims/dedupes fields', () => {
    const parsed = createEntrySchema.safeParse({
      claim: '  Use SQLite WAL mode.  ',
      rationale: 'Safer concurrent reads.',
      kind: ' decision ',
      project: ' shared-agent-memory ',
      source_agent: ' web-ui ',
      tags: ['sqlite', ' sqlite ', 'db'],
    });
    expect(parsed.success).toBe(true);
    if (parsed.success) {
      expect(parsed.data.kind).toBe('decision');
      expect(parsed.data.project).toBe('shared-agent-memory');
      expect(parsed.data.source_agent).toBe('web-ui');
      expect(parsed.data.tags).toEqual(['sqlite', 'db']);
    }
  });

  it('rejects empty/whitespace claim and over-length fields', () => {
    expect(createEntrySchema.safeParse({ claim: '   ', kind: 'decision', tags: [] }).success).toBe(
      false,
    );
    expect(
      createEntrySchema.safeParse({
        claim: 'x'.repeat(MAX_CLAIM_CHARS + 1),
        kind: 'decision',
        tags: [],
      }).success,
    ).toBe(false);
    expect(
      createEntrySchema.safeParse({
        claim: 'ok',
        rationale: 'r'.repeat(MAX_RATIONALE_CHARS + 1),
        kind: 'decision',
        tags: [],
      }).success,
    ).toBe(false);
    expect(
      createEntrySchema.safeParse({
        claim: 'ok',
        kind: 'k'.repeat(MAX_KIND_CHARS + 1),
        tags: [],
      }).success,
    ).toBe(false);
    expect(
      createEntrySchema.safeParse({
        claim: 'ok',
        kind: 'decision',
        project: 'p'.repeat(MAX_META_CHARS + 1),
        tags: [],
      }).success,
    ).toBe(false);
    expect(
      createEntrySchema.safeParse({
        claim: 'ok',
        kind: 'decision',
        tags: Array.from({ length: MAX_TAGS + 1 }, (_, i) => `t${i}`),
      }).success,
    ).toBe(false);
  });
});

describe('revise schema & content revision detection', () => {
  it('treats whitespace/case-only claim differences as in-place metadata edits', () => {
    expect(
      isContentRevision(
        { claim: 'Use SQLite.', rationale: 'Fast' },
        { claim: '  use   sqlite. ', rationale: 'Fast' },
      ),
    ).toBe(false);
  });

  it('detects claim or rationale changes as new revisions', () => {
    expect(
      isContentRevision(
        { claim: 'Use SQLite.', rationale: 'Fast' },
        { claim: 'Use Postgres.', rationale: 'Fast' },
      ),
    ).toBe(true);
    expect(
      isContentRevision(
        { claim: 'Use SQLite.', rationale: null },
        { claim: 'Use SQLite.', rationale: 'Added why' },
      ),
    ).toBe(true);
  });

  it('detects clearing rationale as a content change', () => {
    expect(contentChanges({ claim: 'Use SQLite.', rationale: 'Fast' }, { claim: 'Use SQLite.', rationale: '' })).toBe(true);
    expect(isContentRevision({ claim: 'Use SQLite.', rationale: 'Fast' }, { claim: 'Use SQLite.', rationale: '' })).toBe(true);
  });

  it('ignores whitespace-only differences in contentChanges', () => {
    expect(
      contentChanges(
        { claim: 'Use SQLite.', rationale: 'Fast' },
        { claim: '  use   sqlite. ', rationale: '  Fast  ' },
      ),
    ).toBe(false);
  });

  it('rejects source_agent longer than MAX_META_CHARS on edit', () => {
    const schema = buildReviseSchema({
      status: 'active',
      claim: 'Original claim.',
      rationale: 'Original why.',
    });
    const bad = schema.safeParse({
      claim: 'Original claim.',
      rationale: 'Original why.',
      tags: [],
      source_agent: 'a'.repeat(MAX_META_CHARS + 1),
    });
    expect(bad.success).toBe(false);
    if (!bad.success) {
      expect(parseErrors(bad).source_agent).toBe(
        `Agent must be at most ${MAX_META_CHARS} characters`,
      );
    }
    expect(
      schema.safeParse({
        claim: 'Original claim.',
        rationale: 'Original why.',
        tags: [],
        source_agent: 'a'.repeat(MAX_META_CHARS),
      }).success,
    ).toBe(true);
  });

  it('blocks claim/rationale changes on superseded or rejected entries while allowing tags/project', () => {
    const schema = buildReviseSchema({
      status: 'rejected',
      claim: 'Original claim.',
      rationale: 'Original why.',
    });
    expect(
      schema.safeParse({
        claim: 'Original claim.',
        rationale: 'Original why.',
        project: 'new-proj',
        tags: ['archived'],
      }).success,
    ).toBe(true);
    const bad = schema.safeParse({
      claim: 'Changed claim.',
      rationale: 'Original why.',
      tags: [],
    });
    expect(bad.success).toBe(false);
    if (!bad.success) {
      expect(bad.error.issues[0]?.message).toContain('rejected');
    }
  });
});

describe('searchQuerySchema', () => {
  it('enforces MAX_QUERY_CHARS', () => {
    expect(searchQuerySchema.safeParse('a'.repeat(MAX_QUERY_CHARS)).success).toBe(true);
    expect(searchQuerySchema.safeParse('a'.repeat(MAX_QUERY_CHARS + 1)).success).toBe(false);
  });
});
