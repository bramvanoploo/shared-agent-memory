import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { computeNextOverride, resolveEffectiveScheme } from './theme.svelte';

const bootstrapSource = readFileSync(
  fileURLToPath(new URL('../../public/theme-bootstrap.js', import.meta.url)),
  'utf8',
);

function runBootstrap(options: {
  override?: string;
  prefersDark: boolean;
  snapshot?: { dark: boolean; bg?: string; fg?: string; primary?: string };
}) {
  const classes = new Set<string>();
  const props = new Map<string, string>();
  const storage = new Map<string, string>();
  if (options.override) storage.set('sam-theme-override', options.override);
  if (options.snapshot) storage.set('sam-theme-bootstrap', JSON.stringify(options.snapshot));

  const root = {
    classList: {
      toggle(name: string, force?: boolean) {
        const on = force ?? !classes.has(name);
        if (on) classes.add(name);
        else classes.delete(name);
        return on;
      },
      add(name: string) {
        classes.add(name);
      },
      remove(name: string) {
        classes.delete(name);
      },
      contains(name: string) {
        return classes.has(name);
      },
    },
    style: {
      setProperty(key: string, value: string) {
        props.set(key, value);
      },
      removeProperty(key: string) {
        props.delete(key);
      },
    },
  };
  const localStorage = {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => void storage.set(key, value),
    removeItem: (key: string) => void storage.delete(key),
  };
  const window = {
    matchMedia: (query: string) => ({
      matches: query === '(prefers-color-scheme: dark)' ? options.prefersDark : false,
    }),
  };

  new Function('document', 'window', 'localStorage', bootstrapSource)(
    { documentElement: root },
    window,
    localStorage,
  );
  return { dark: classes.has('dark'), props };
}

describe('theme bootstrap', () => {
  it('defers to the OS in system mode instead of a stale snapshot', () => {
    const result = runBootstrap({
      prefersDark: false,
      snapshot: { dark: true, bg: '#0b0e12', fg: '#f4f4f5', primary: '#3b82f6' },
    });
    expect(result.dark).toBe(false);
    expect(result.props.size).toBe(0);
  });

  it('follows the OS in system mode when there is no snapshot', () => {
    expect(runBootstrap({ prefersDark: true }).dark).toBe(true);
    expect(runBootstrap({ prefersDark: false }).dark).toBe(false);
  });

  it('applies a pinned override over the OS and any snapshot', () => {
    const pinnedDark = runBootstrap({
      override: 'dark',
      prefersDark: false,
      snapshot: { dark: false },
    });
    expect(pinnedDark.dark).toBe(true);

    const pinnedLight = runBootstrap({
      override: 'light',
      prefersDark: true,
      snapshot: { dark: true },
    });
    expect(pinnedLight.dark).toBe(false);
  });
});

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
