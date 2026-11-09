import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: 'tests',
  retries: 0,
  reporter: [['list'], ['json', { outputFile: process.env.AHI_TRACE_UI ?? 'test-results/trace-ui.json' }]],
  use: {
    baseURL: process.env.AHI_UI_URL ?? 'http://localhost:5173',
  },
});
