const { defineConfig } = require('@playwright/test');
const path = require('node:path');
const reportDir = process.env.BOOKADAPTOR_E2E_REPORT_DIR;

module.exports = defineConfig({
  testDir: './tests/e2e',
  testMatch: '**/*.spec.cjs',
  outputDir: reportDir ? path.join(reportDir, 'browser') : 'test-results/browser',
  fullyParallel: false,
  workers: 1,
  retries: 0, // Replaying a failed generation click can submit a second paid job.
  timeout: 120_000,
  expect: { timeout: 20_000 },
  reporter: [['list'], ['html', { open: 'never', ...(reportDir ? { outputFolder: path.join(reportDir, 'report') } : {}) }],
    ['json', { outputFile: reportDir ? path.join(reportDir, 'e2e.json') : 'test-results/e2e.json' }]],
  use: {
    baseURL: process.env.BOOKADAPTOR_E2E_URL || 'http://localhost:8082',
    browserName: 'chromium',
    viewport: { width: 1920, height: 1080 },
    ignoreHTTPSErrors: true,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'retain-on-failure',
    actionTimeout: 20_000,
    navigationTimeout: 60_000,
  },
});
