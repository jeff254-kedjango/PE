// Playwright configuration for the authentication browser tests.
//
// Run through ./run-auth-e2e.sh, which starts a throwaway API + database + Redis + dev server
// and exports the E2E_* variables read here. @playwright/test is resolved through NODE_PATH
// (the repo's e2e convention — see commerce/e2e/README.md), so this package's dependencies
// are unchanged. Tests are named *.e2e.cjs so vitest (which collects *.test.* / *.spec.*) never
// picks them up.
const path = require('path');
const { defineConfig, devices } = require('@playwright/test');

const outputRoot = process.env.E2E_OUTPUT_DIR || path.join(require('os').tmpdir(), 'weespas-auth-e2e-results');

module.exports = defineConfig({
  testDir: __dirname,
  testMatch: /.*\.e2e\.cjs$/,
  globalSetup: path.join(__dirname, 'global-setup.cjs'),
  // One worker, in order: the scenarios share one API (and its rate limits) on purpose.
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 120_000,
  expect: { timeout: 10_000 },
  // Artifacts go OUTSIDE the repository. Traces and screenshots are kept only for failures;
  // they can show the throwaway test codes typed during a run, never real ones (the stack has
  // no SMS provider and no real accounts).
  outputDir: path.join(outputRoot, 'artifacts'),
  reporter: [['list'], ['json', { outputFile: path.join(outputRoot, 'results.json') }]],
  use: {
    baseURL: process.env.E2E_WEB_URL,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'off',
    actionTimeout: 15_000,
  },
  projects: [
    {
      name: 'desktop',
      use: { ...devices['Desktop Chrome'], viewport: { width: 1280, height: 800 } },
    },
    {
      // Narrow touch viewport (393 × 851).
      name: 'mobile',
      use: { ...devices['Pixel 5'] },
    },
  ],
});
