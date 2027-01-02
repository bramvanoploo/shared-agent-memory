const THEME_OVERRIDE_KEY = 'sam-theme-override';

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

  apply() {
    if (typeof document === 'undefined') return;
    document.documentElement.classList.toggle('dark', this.isDark);
  }
}

export const themeStore = new ThemeStore();
