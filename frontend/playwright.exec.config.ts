import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { defineConfig, devices } from "@playwright/test";
import { executablePath } from "./playwright.config";

// Two suites on backends of their own. tests/session: the session lines, with Mock sessions
// (`backend/scripts/serve_fake_session.py`, specs/claude-session-lines Task 26). tests/exec:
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
const SESSION_BACKEND_PORT = Number(process.env.SESSION_E2E_BACKEND_PORT ?? 18767);
const SESSION_WEB_PORT = Number(process.env.SESSION_E2E_WEB_PORT ?? 15176);
// The folder with the projects of the session backend; the workers find it in their environment.
process.env.SESSION_E2E_DIR ??= mkdtempSync(join(tmpdir(), "ala-session-"));
const python = process.env.EXEC_E2E_PYTHON ?? "python3";

export default defineConfig({
  timeout: 120_000,
  expect: { timeout: 30_000 },
  fullyParallel: false,
  workers: 1,
  forbidOnly: !!process.env.CI,
  reporter: [["list"]],
  use: { ...devices["Desktop Chrome"], launchOptions: { executablePath }, trace: "retain-on-failure" },
  projects: [
    { name: "exec", testDir: "./tests/exec", use: { baseURL: `http://localhost:${WEB_PORT}` } },
    { name: "session", testDir: "./tests/session", timeout: 40_000, use: { actionTimeout: 10_000, baseURL: `http://localhost:${SESSION_WEB_PORT}` } },
  ],
  webServer: [
    {
      command: `${python} ../backend/scripts/serve_fake_session.py --port ${SESSION_BACKEND_PORT} --pace 0.25 --dir ${process.env.SESSION_E2E_DIR}`,
      url: `http://127.0.0.1:${SESSION_BACKEND_PORT}/api/health`,
      reuseExistingServer: false,
      timeout: 60_000,
    },
    {
      command: `npx vite --port ${SESSION_WEB_PORT} --strictPort`,
      url: `http://localhost:${SESSION_WEB_PORT}`,
      env: { VITE_BACKEND_URL: `http://127.0.0.1:${SESSION_BACKEND_PORT}` },
      reuseExistingServer: false,
      timeout: 60_000,
    },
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
