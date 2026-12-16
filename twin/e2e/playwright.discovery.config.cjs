// Playwright configuration of the WP-C11 LIVE full-stack discovery journey (discovery-fullstack.live.cjs), run ONLY
// through `python -m PE.twin.e2e.discovery_fullstack` (real Weespas + Commerce + Twin processes). Named *.live.cjs so
// the twin suite's own configuration (*.e2e.cjs) never picks it up without those services.
const path = require('path');
const { defineConfig, devices } = require('@playwright/test');

const outputRoot = process.env.E2E_OUTPUT_DIR || path.join(require('os').tmpdir(), 'wpc11-live-results');

module.exports = defineConfig({
  testDir: __dirname,
  testMatch: /discovery-fullstack\.live\.cjs$/,
  fullyParallel: false,
  workers: 1,
  retries: 0,
  timeout: 480_000,
  expect: { timeout: 20_000 },
  outputDir: path.join(outputRoot, 'artifacts'),
  reporter: [['list'], ['json', { outputFile: path.join(outputRoot, 'results.json') }], ['junit', { outputFile: path.join(outputRoot, 'results.junit.xml') }]],
  use: {
    trace: 'on',
    screenshot: 'only-on-failure',
    video: 'off',
    actionTimeout: 20_000,
    launchOptions: { args: ['--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist', '--enable-webgl'] },
  },
  projects: [{ name: 'desktop', use: { ...devices['Desktop Chrome'], viewport: { width: 1440, height: 900 } } }],
});
