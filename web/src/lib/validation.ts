import { z } from 'zod';
import type { EntryStatus } from './types';

// Exact limits mirroring src/memstore/store.py.
export const MAX_CLAIM_CHARS = 20_000;
export const MAX_RATIONALE_CHARS = 20_000;
export const MAX_QUERY_CHARS = 2_000;
export const MAX_TAGS = 32;
export const MAX_TAG_CHARS = 64;
export const MAX_KIND_CHARS = 64;
export const MAX_META_CHARS = 256;

export const KIND_PRESETS = ['decision', 'preference', 'fact', 'root_cause', 'note'] as const;

export function normalizeClaim(claim: string): string {
  return claim.trim().replace(/\s+/g, ' ').toLowerCase();
}

export const tagSchema = z
  .string()
  .transform((v) => v.trim())
  .refine((v) => v.length > 0, 'Tag cannot be empty')
  .refine(
    (v) => v.length <= MAX_TAG_CHARS,
    `Tag must be at most ${MAX_TAG_CHARS} characters`,
  );

export function validateTag(raw: string, existing: string[]): { ok: true; value: string } | { ok: false; error: string } {
  const parsed = tagSchema.safeParse(raw);
  if (!parsed.success) {
    return { ok: false, error: parsed.error.issues[0]?.message ?? 'Invalid tag' };
  }
  if (existing.includes(parsed.data)) {
    return { ok: false, error: `Tag "${parsed.data}" is already added` };
  }
  if (existing.length >= MAX_TAGS) {
    return { ok: false, error: `Maximum of ${MAX_TAGS} tags reached` };
  }
  return { ok: true, value: parsed.data };
}

export const tagsArraySchema = z
  .array(tagSchema)
  .max(MAX_TAGS, `At most ${MAX_TAGS} tags are allowed`)
  .transform((arr) => {
    const out: string[] = [];
    for (const tag of arr) {
      if (!out.includes(tag)) out.push(tag);
    }
    return out;
  });

export const createEntrySchema = z.object({
  claim: z
    .string()
    .refine((v) => v.trim().length > 0, 'Claim is required')
    .refine(
      (v) => v.length <= MAX_CLAIM_CHARS,
      `Claim must be at most ${MAX_CLAIM_CHARS.toLocaleString()} characters`,
    ),
  rationale: z
    .string()
    .refine(
      (v) => v.length <= MAX_RATIONALE_CHARS,
      `Rationale must be at most ${MAX_RATIONALE_CHARS.toLocaleString()} characters`,
    )
    .optional(),
  kind: z
    .string()
    .refine((v) => v.trim().length > 0, 'Kind is required')
    .refine(
      (v) => v.trim().length <= MAX_KIND_CHARS,
      `Kind must be at most ${MAX_KIND_CHARS} characters`,
    )
    .transform((v) => v.trim()),
  project: z
    .string()
    .refine(
      (v) => v.trim().length <= MAX_META_CHARS,
      `Project must be at most ${MAX_META_CHARS} characters`,
    )
    .transform((v) => v.trim())
    .optional(),
  source_agent: z
    .string()
    .refine(
      (v) => v.trim().length <= MAX_META_CHARS,
      `Agent must be at most ${MAX_META_CHARS} characters`,
    )
    .transform((v) => v.trim())
    .optional(),
  tags: tagsArraySchema,
});

export function buildReviseSchema(original: {
  status: EntryStatus;
  claim: string;
  rationale: string | null;
}) {
  return z
    .object({
      claim: z
        .string()
        .refine((v) => v.trim().length > 0, 'Claim is required')
        .refine(
          (v) => v.length <= MAX_CLAIM_CHARS,
          `Claim must be at most ${MAX_CLAIM_CHARS.toLocaleString()} characters`,
        ),
      rationale: z
        .string()
        .refine(
          (v) => v.length <= MAX_RATIONALE_CHARS,
          `Rationale must be at most ${MAX_RATIONALE_CHARS.toLocaleString()} characters`,
        )
        .optional(),
      project: z
        .string()
        .refine(
          (v) => v.trim().length <= MAX_META_CHARS,
          `Project must be at most ${MAX_META_CHARS} characters`,
        )
        .transform((v) => v.trim())
        .optional(),
      tags: tagsArraySchema,
    })
    .superRefine((data, ctx) => {
      const claimChanged = normalizeClaim(data.claim) !== normalizeClaim(original.claim);
      const rationaleVal = (data.rationale ?? '').trim() || null;
      const origRationale = (original.rationale ?? '').trim() || null;
      const rationaleChanged = rationaleVal !== origRationale;
      if (original.status !== 'active' && (claimChanged || rationaleChanged)) {
        ctx.addIssue({
          code: z.ZodIssueCode.custom,
          path: [claimChanged ? 'claim' : 'rationale'],
          message: `Cannot edit content of a ${original.status} entry (only tags and project can be updated in place).`,
        });
      }
    });
}

export function isContentRevision(
  original: { claim: string; rationale: string | null },
  next: { claim: string; rationale: string },
): boolean {
  const claimChanged = normalizeClaim(next.claim) !== normalizeClaim(original.claim);
  const nextRat = next.rationale.trim() || null;
  const origRat = (original.rationale ?? '').trim() || null;
  return claimChanged || nextRat !== origRat;
}

export const searchQuerySchema = z
  .string()
  .refine(
    (v) => v.length <= MAX_QUERY_CHARS,
    `Search query must be at most ${MAX_QUERY_CHARS.toLocaleString()} characters`,
  );
