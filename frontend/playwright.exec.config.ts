import { defineConfig, devices } from "@playwright/test";
import { executablePath } from "./playwright.config";

// Execution-station browser test (execution-station Task 24, AC11): the real HUD against the real
// backend with RUNNER_MODE=fake and the Mock LLM. No Docker, no database, no API key.
//
//   EXEC_E2E_PYTHON=<python with backend deps> npm run e2e:exec
//
// It starts `backend/scripts/serve_fake_exec.py` (in-memory, empty project "demo") and the Vite dev
// server (which proxies /api and /ws to it). The first run fails once and is reworked, so the
// backend is started fresh for the run: reuseExistingServer is off on purpose.
const BACKEND_PORT = Number(process.env.EXEC_E2E_BACKEND_PORT ?? 18765);
const WEB_PORT = Number(process.env.EXEC_E2E_WEB_PORT ?? 15174);
const python = process.env.EXEC_E2E_PYTHON ?? "python3";

export default defineConfig({
  testDir: "./tests/exec",
  timeout: 120_000,
  expect: { timeout: 30_000 },
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  reporter: [["list"]],
  use: { baseURL: `http://localhost:${WEB_PORT}`, trace: "retain-on-failure" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"], launchOptions: { executablePath } } }],
  webServer: [
    {
      command: `${python} ../backend/scripts/serve_fake_exec.py --port ${BACKEND_PORT}`,
      url: `http://127.0.0.1:${BACKEND_PORT}/api/health`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      command: `npx vite --port ${WEB_PORT} --strictPort`,
      url: `http://localhost:${WEB_PORT}`,
      env: { VITE_BACKEND_URL: `http://127.0.0.1:${BACKEND_PORT}` },
      reuseExistingServer: false,
      timeout: 60_000,
    },
  ],
});
