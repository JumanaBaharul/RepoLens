import { defineConfig } from '@playwright/test';
import { resolve } from 'node:path';

export default defineConfig({
  testDir: './e2e',
  timeout: 90000,
  workers: 1,
  use: {
    baseURL: 'http://localhost:5173',
    channel: process.env.REPOLENS_E2E_CHANNEL || 'msedge',
    colorScheme: 'dark',
    viewport: { width: 1440, height: 1000 },
    trace: 'retain-on-failure',
  },
  webServer: [
    {
      command: process.env.REPOLENS_E2E_PYTHON
        ? `"${process.env.REPOLENS_E2E_PYTHON}" -m browser_app`
        : 'uv run --locked --extra dev --extra ml python -m browser_app',
      cwd: resolve(import.meta.dirname, '../backend'),
      env: { PYTHONPATH: 'tests' },
      url: 'http://127.0.0.1:8000/api/v1/health/live',
    },
    { command: 'npm run dev', url: 'http://localhost:5173', cwd: import.meta.dirname },
  ],
});
