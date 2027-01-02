import { describe, expect, it } from 'vitest';
import { computeNextOverride, resolveEffectiveScheme } from './theme.svelte';

describe('theme scheme resolution', () => {
  it('follows system preference when override is system', () => {
    expect(resolveEffectiveScheme('system', false)).toBe('light');
    expect(resolveEffectiveScheme('system', true)).toBe('dark');
  });

  it('respects explicit light/dark overrides', () => {
    expect(resolveEffectiveScheme('dark', false)).toBe('dark');
    expect(resolveEffectiveScheme('light', true)).toBe('light');
  });

  it('computes two-state toggle returning to system when matching OS', () => {
    // OS light: system -> dark -> system
    expect(computeNextOverride('system', false)).toBe('dark');
    expect(computeNextOverride('dark', false)).toBe('system');
    // OS dark: system -> light -> system
    expect(computeNextOverride('system', true)).toBe('light');
    expect(computeNextOverride('light', true)).toBe('system');
    // If OS shifted while pinned dark, toggling goes to light (opposite of rendered)
    expect(computeNextOverride('dark', true)).toBe('light');
  });
});
