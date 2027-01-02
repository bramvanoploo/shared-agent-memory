import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './e2e',
  timeout: 30_000,
  retries: 0,
  workers: 1,
  use: {
    baseURL: 'http://127.0.0.1:18881',
    viewport: { width: 1280, height: 800 },
    screenshot: 'only-on-failure',
  },
  projects: [
    {
      name: 'chromium',
      use: { browserName: 'chromium' },
    },
  ],
  webServer: [
    {
      command: 'uv run --project .. python e2e/start-test-server.py 18881',
      url: 'http://127.0.0.1:18881/health',
      reuseExistingServer: false,
      timeout: 20_000,
    },
    {
      command: 'MEMORY_API_KEY=e2e-key-1 uv run --project .. python e2e/start-test-server.py 18882',
      url: 'http://127.0.0.1:18882/health',
      reuseExistingServer: false,
      timeout: 20_000,
    },
  ],
});
