import { defineConfig } from '@playwright/test';

// Two projects. "dev" checks the development environment from compose (the v0 placeholder health). "install"
// drives the installer's screens against a manager running the real install API over the unit tests' fakes
// (backend/tests/support/uiserver.py), with its own dev server, so no test here touches Docker.
const fake = process.env.AHI_FAKE_MANAGER_URL ?? 'http://localhost:18368';

export default defineConfig({
  testDir: 'tests',
  retries: 0,
  workers: 1,
  reporter: [['list'], ['json', { outputFile: process.env.AHI_TRACE_UI ?? 'test-results/trace-ui.json' }]],
  projects: [
    {
      name: 'dev',
      testMatch: 'health.spec.js',
      use: { baseURL: process.env.AHI_UI_URL ?? 'http://localhost:5173' },
    },
    {
      name: 'install',
      testIgnore: 'health.spec.js',
      use: { baseURL: 'http://localhost:5174' },
    },
  ],
  webServer: {
    command: 'npx vite dev --port 5174 --strictPort',
    url: 'http://localhost:5174',
    env: { AHI_BACKEND_URL: fake },
    reuseExistingServer: false,
    timeout: 120000,
  },
});
