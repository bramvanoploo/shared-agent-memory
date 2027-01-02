const THEME_OVERRIDE_KEY = 'sam-theme-override';
const BOOTSTRAP_KEY = 'sam-theme-bootstrap';

const LIGHT_BACKGROUND = '#f4f4f5';
const DARK_BACKGROUND = '#0b0e12';
const LIGHT_FOREGROUND = '#18181b';
const DARK_FOREGROUND = '#f4f4f5';
const LIGHT_PRIMARY = '#2563eb';
const DARK_PRIMARY = '#3b82f6';

export type ThemeOverride = 'system' | 'light' | 'dark';

export function resolveEffectiveScheme(
  override: ThemeOverride,
  prefersDark: boolean,
): 'light' | 'dark' {
  if (override === 'light' || override === 'dark') return override;
  return prefersDark ? 'dark' : 'light';
}

export function computeNextOverride(
  currentOverride: ThemeOverride,
  prefersDark: boolean,
): ThemeOverride {
  const effective = resolveEffectiveScheme(currentOverride, prefersDark);
  const target: 'light' | 'dark' = effective === 'dark' ? 'light' : 'dark';
  const system: 'light' | 'dark' = prefersDark ? 'dark' : 'light';
  return target === system ? 'system' : target;
}

function readOverride(): ThemeOverride {
  try {
    const val = localStorage.getItem(THEME_OVERRIDE_KEY);
    if (val === 'light' || val === 'dark') return val;
  } catch {
    // Storage unavailable.
  }
  return 'system';
}

function writeOverride(next: ThemeOverride) {
  try {
    if (next === 'system') {
      localStorage.removeItem(THEME_OVERRIDE_KEY);
    } else {
      localStorage.setItem(THEME_OVERRIDE_KEY, next);
    }
  } catch {
    // Storage unavailable.
  }
}

class ThemeStore {
  override = $state<ThemeOverride>(typeof window !== 'undefined' ? readOverride() : 'system');
  prefersDark = $state<boolean>(
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-color-scheme: dark)').matches
      : false,
  );

  private initialized = false;

  get effectiveScheme(): 'light' | 'dark' {
    return resolveEffectiveScheme(this.override, this.prefersDark);
  }

  get isDark(): boolean {
    return this.effectiveScheme === 'dark';
  }

  init() {
    if (this.initialized || typeof window === 'undefined') return;
    this.initialized = true;

    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    mq.addEventListener('change', (ev) => {
      this.prefersDark = ev.matches;
      this.apply();
    });

    window.addEventListener('storage', (ev) => {
      if (ev.key === THEME_OVERRIDE_KEY) {
        this.override = ev.newValue === 'light' || ev.newValue === 'dark' ? ev.newValue : 'system';
        this.apply();
      }
    });

    this.apply();
  }

  toggle() {
    const next = computeNextOverride(this.override, this.prefersDark);
    this.override = next;
    writeOverride(next);
    this.apply();
  }

  private persistBootstrap(isDark: boolean) {
    try {
      localStorage.setItem(
        BOOTSTRAP_KEY,
        JSON.stringify({
          dark: isDark,
          bg: isDark ? DARK_BACKGROUND : LIGHT_BACKGROUND,
          fg: isDark ? DARK_FOREGROUND : LIGHT_FOREGROUND,
          primary: isDark ? DARK_PRIMARY : LIGHT_PRIMARY,
        }),
      );
    } catch {
      // Best-effort pre-paint cache.
    }
  }

  apply() {
    if (typeof document === 'undefined') return;
    const root = document.documentElement;
    // Clear any inline vars placed by theme-bootstrap.js so CSS tokens rule cleanly.
    root.style.removeProperty('--background');
    root.style.removeProperty('--foreground');
    root.style.removeProperty('--primary');

    const isDark = this.isDark;
    root.classList.toggle('dark', isDark);
    this.persistBootstrap(isDark);
  }
}

export const themeStore = new ThemeStore();
