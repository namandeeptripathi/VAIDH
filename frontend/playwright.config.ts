import { defineConfig, devices } from "@playwright/test";

const FRONTEND_PORT = Number(process.env.VAIDH_E2E_FRONTEND_PORT ?? "3100");
const BACKEND_PORT = Number(process.env.VAIDH_E2E_BACKEND_PORT ?? "8100");
const FRONTEND_ORIGIN = `http://localhost:${FRONTEND_PORT}`;
const BACKEND_ORIGIN = `http://localhost:${BACKEND_PORT}`;

export default defineConfig({
  testDir: "./e2e",
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"]],
  timeout: 30_000,
  expect: {
    timeout: 10_000,
  },
  use: {
    baseURL: FRONTEND_ORIGIN,
    reducedMotion: "reduce",
    trace: "on-first-retry",
    screenshot: "only-on-failure",
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
  webServer: [
    {
      command: "../backend/.venv/bin/python ../backend/scripts/run_e2e_backend.py",
      url: `${BACKEND_ORIGIN}/api/v1/health`,
      reuseExistingServer: false,
      timeout: 60_000,
      env: {
        VAIDH_E2E_BACKEND_PORT: String(BACKEND_PORT),
        VAIDH_E2E_FRONTEND_ORIGIN: FRONTEND_ORIGIN,
        VAIDH_E2E_PASSWORD: process.env.VAIDH_E2E_PASSWORD ?? "vaidh-local-demo-pass",
      },
    },
    {
      command: `npx next dev -p ${FRONTEND_PORT}`,
      url: `${FRONTEND_ORIGIN}/login`,
      reuseExistingServer: false,
      timeout: 90_000,
      env: {
        NEXT_PUBLIC_API_BASE_URL: BACKEND_ORIGIN,
      },
    },
  ],
});
