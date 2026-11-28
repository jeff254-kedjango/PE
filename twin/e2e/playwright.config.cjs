// Playwright configuration of the twin identity-review browser suite.
//
// Run through `python -m PE.twin.e2e.stack` (ci/test-twin-e2e.sh), which starts the throwaway stack and exports
// TWIN_E2E_STATE / TWIN_E2E_WEB_URL / E2E_OUTPUT_DIR. @playwright/test is resolved through NODE_PATH (the repo's
// e2e convention: ci/e2e-tools). Tests are named *.e2e.cjs.
const path = require('path');
const { defineConfig, devices } = require('@playwright/test');

const outputRoot = process.env.E2E_OUTPUT_DIR || path.join(require('os').tmpdir(), 'twin-e2e-results');

module.exports = defineConfig({
  testDir: __dirname,
  testMatch: /.*\.e2e\.cjs$/,
  // One worker, in file order: the scenarios share one database on purpose (each uses its own buildings).
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 90_000,
  expect: { timeout: 15_000 },
  outputDir: path.join(outputRoot, 'artifacts'),
  reporter: [['list'], ['json', { outputFile: path.join(outputRoot, 'results.json') }]],
  use: {
    baseURL: process.env.TWIN_E2E_WEB_URL,
    // A trace of EVERY test is kept: the run is also the evidence that a browser was driven end to end.
    trace: 'on',
    screenshot: 'only-on-failure',
    video: 'off',
    actionTimeout: 15_000,
    launchOptions: {
      // deck.gl needs WebGL2; headless Chromium provides it in software.
      args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--enable-webgl'],
    },
  },
  projects: [{ name: 'desktop', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } }],
});
