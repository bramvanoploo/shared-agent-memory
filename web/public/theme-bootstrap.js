// Applies the effective theme before first paint so startup never flashes the
// wrong scheme. Palette colours come from app.css; only the dark class toggles.
try {
  const root = document.documentElement;
  let override = null;
  try {
    override = localStorage.getItem('sam-theme-override');
  } catch {
    // Storage unavailable: treat as system mode.
  }
  const prefersDark =
    typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-color-scheme: dark)').matches;
  const dark = override === 'dark' || (override !== 'light' && prefersDark);
  root.classList.toggle('dark', dark);
} catch {
  // matchMedia unavailable: keep default palette.
}
