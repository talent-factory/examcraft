import { defineConfig, devices } from '@playwright/test';

/**
 * Playwright E2E Test Configuration
 *
 * Tests critical user flows (auth, document library, visibility, token
 * refresh) against a running dev stack; see e2e/README.md.
 */
// The dev stack of a developer usually occupies port 3000: a throwaway stack
// (EXAMCRAFT-293) points the suite at another origin via E2E_BASE_URL.
const BASE_URL = process.env.E2E_BASE_URL ?? 'http://localhost:3000';

export default defineConfig({
  testDir: './e2e',

  // Maximum time one test can run
  timeout: 30 * 1000,

  // Test execution settings
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: process.env.CI ? 1 : undefined,

  // Reporter configuration
  reporter: [
    ['html'],
    ['list'],
    ['junit', { outputFile: 'test-results/junit.xml' }]
  ],

  // Shared settings for all tests
  use: {
    // Base URL for navigation
    baseURL: BASE_URL,

    // Collect trace on failure
    trace: 'on-first-retry',

    // Screenshot on failure
    screenshot: 'only-on-failure',

    // Video on failure
    video: 'retain-on-failure',
  },

  // Configure projects for browsers
  // Note: Firefox and WebKit have timing issues with some tests
  // Focus on Chromium for CI stability, enable others for local cross-browser testing
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
    // Uncomment for cross-browser testing:
    // {
    //   name: 'firefox',
    //   use: { ...devices['Desktop Firefox'] },
    // },
    // {
    //   name: 'webkit',
    //   use: { ...devices['Desktop Safari'] },
    // },
  ],

  // Run local dev server before starting tests
  // With E2E_BASE_URL the frontend is started by the caller (throwaway stack on
  // another port): `bun start` would only bind port 3000.
  webServer: process.env.E2E_BASE_URL
    ? undefined
    : {
      command: 'bun start',
      url: BASE_URL,
      reuseExistingServer: !process.env.CI,
      timeout: 120 * 1000,
    },
});
