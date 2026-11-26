import { defineConfig } from '@playwright/test'
import { AUTH, AUTH_PORT, MOCK, MOCK_PORT } from './e2e/ports'

// Two static builds served by `vite preview` (no Worker):
//   MOCK_PORT (4173)  mock mode, login gate off  (dist-e2e)
//   AUTH_PORT (4174)  production build, login on (dist-auth) — /api/* is stubbed per test with page.route
export default defineConfig({
  testDir: 'e2e',
  outputDir: 'test-results',
  timeout: 60_000,
  expect: { timeout: 15_000 },
  fullyParallel: true,
  reporter: [['list']],
  // Service workers are blocked so page.route() sees every request; e2e/pwa.spec.ts turns them back on.
  use: { baseURL: MOCK, trace: 'retain-on-failure', serviceWorkers: 'block' },
  projects: [
    {
      name: 'mobile',
      use: {
        browserName: 'chromium',
        viewport: { width: 390, height: 844 },
        deviceScaleFactor: 2,
        isMobile: true,
        hasTouch: true,
      },
    },
    {
      name: 'desktop',
      use: { browserName: 'chromium', viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1 },
    },
  ],
  webServer: [
    {
      command: `npx vite build --mode e2e --outDir dist-e2e --emptyOutDir && npx vite preview --outDir dist-e2e --port ${MOCK_PORT} --strictPort`,
      url: MOCK,
      reuseExistingServer: false,
      timeout: 120_000,
    },
    {
      command: `npx vite build --outDir dist-auth --emptyOutDir && npx vite preview --outDir dist-auth --port ${AUTH_PORT} --strictPort`,
      url: AUTH,
      reuseExistingServer: false,
      timeout: 120_000,
    },
  ],
})
