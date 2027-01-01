import { defineConfig, devices } from "@playwright/test";

/**
 * Fox in the Box — Playwright config.
 *
 * Phase 0 (v0.7.7): rails + one /health spec. Single container on port 8801.
 * Phase 1 (v0.7.8): adds 12 specs covering wizard + endpoints + overlay + retry.
 * Phase 2 (deferred): scales to 4 isolated containers on 8801-8804 with the
 *   `full` matrix shape already wired in this config.
 *
 * Worker / retry policy:
 * - PR-triggered (CI=true, not nightly): 4 workers, 1 retry. Stays under the
 *   5-minute budget per the smoke job's purpose.
 * - Nightly cron (CI=true + PLAYWRIGHT_NIGHTLY=1): 4 workers, 0 retries. A
 *   flaky test on nightly is information — don't paper over it with a retry.
 * - Local (CI unset): 4 workers, 0 retries — fail fast for the developer.
 */

const IS_CI = !!process.env.CI;
const IS_NIGHTLY = process.env.PLAYWRIGHT_NIGHTLY === "1";

// Smoke specs that mutate GLOBAL shared state on the single Fox instance — the
// onboarding flag (/test/reset, /api/setup/{openrouter,skip,complete},
// /test/skip-onboarding), a seeded provider (/test/seed-provider), the persisted
// local-fallback flag (/api/local-fallback/enable), or an injected-failure flag
// (/test/inject-failure). On nightly (`fullyParallel: true`, `workers: 4`,
// `retries: 0`) these raced on that one shared container (#1060, dup #1073): one
// worker's /test/reset re-entered onboarding while another expected the skipped/
// configured state — and note tests/helpers/onboarding.ts itself POSTs
// /api/setup/skip, so even a "read-only" spec can flip onboarding.
//
// The race is closed on two axes: these specs run in the `smoke-stateful` project
// with `workers: 1` (serial — no two mutate at once), AND the read-only `smoke`
// project declares `dependencies: ["smoke-stateful"]` so it only starts AFTER the
// serial lane finishes. The two lanes never overlap, so a read-only band-aid skip
// can't land while a stateful spec is mid-assert after /test/reset. The read-only
// lane itself contains no /test/reset, so its remaining band-aid skips only
// converge toward "complete" and cannot re-enter onboarding.
//
// CONVENTION: a new spec that touches onboarding, providers, settings, model
// selection, or any other GLOBAL instance state MUST be listed here — otherwise
// it is silently mis-filed back into the parallel set. In particular, any spec
// that calls /test/reset (the only call that RE-ENTERS onboarding) MUST be here;
// one left in the read-only lane would reintroduce the race. tests/helpers/
// onboarding.ts is unchanged (defense-in-depth for the convergent skips).
const STATEFUL_SPECS = [
  "**/custom-provider-resolve.spec.ts",
  "**/hostname-overlay.spec.ts",
  "**/model-picker.spec.ts",
  "**/onboarding-api.spec.ts",
  "**/test-hooks-safety.spec.ts",
  "**/wizard-local-fallback.spec.ts",
  "**/wizard-openrouter-flow.spec.ts",
  "**/wizard-renders.spec.ts",
];

export default defineConfig({
  testDir: "./tests",
  // Run tests in parallel within and across files.
  fullyParallel: true,
  // Fail the build on test.only — caught CI bugs in past projects.
  forbidOnly: IS_CI,
  workers: 4,
  retries: IS_CI && !IS_NIGHTLY ? 1 : 0,

  reporter: IS_CI
    ? [["list"], ["html", { open: "never", outputFolder: "playwright-report" }]]
    : [["list"]],

  use: {
    // Base URL: tests can use page.goto('/health') etc. Override per project
    // for the multi-container Phase 2 shape.
    baseURL: process.env.PLAYWRIGHT_BASE_URL || "http://localhost:8801",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "retain-on-failure",
  },

  projects: [
    {
      // Read-only smoke specs — run fully parallel across all workers, but only
      // AFTER the serial `smoke-stateful` lane completes (`dependencies`). The
      // lanes never run concurrently, which is what stops a band-aid
      // /api/setup/skip here (tests/helpers/onboarding.ts) from flipping
      // onboarding while a stateful spec asserts onboarding state after
      // /test/reset. This lane contains zero /test/reset, so its skips only
      // converge toward "complete".
      name: "smoke",
      testDir: "./tests/smoke",
      testIgnore: STATEFUL_SPECS,
      dependencies: ["smoke-stateful"],
      use: { ...devices["Desktop Chrome"] },
    },
    {
      // State-mutating smoke specs — pinned to ONE worker so they never race
      // each other on the single shared Fox instance (#1060). This is a
      // per-project worker cap (Playwright `testProject.workers`), NOT a global
      // one: the `smoke` project above still uses all `workers`, so read-only
      // parallelism — and the nightly flake signal — is preserved.
      name: "smoke-stateful",
      testDir: "./tests/smoke",
      testMatch: STATEFUL_SPECS,
      workers: 1,
      use: { ...devices["Desktop Chrome"] },
    },
    // Release-only project — exists ONLY under FITB_RELEASE_E2E so that bare
    // `playwright test` (the documented pnpm test:e2e invocation, which runs
    // ALL projects) and playwright.yml's Phase-0 `--list` are byte-identical
    // without the env var. Executed at release time via
    // `FITB_RELEASE_E2E=1 pnpm exec playwright test --project=release`
    // against the PR-built image.
    ...(process.env.FITB_RELEASE_E2E
      ? [{ name: "release", testDir: "./tests/release" }]
      : []),
    // Phase 1+ projects (matrix shape — no specs yet). Kept commented so the
    // shape is visible to future contributors but doesn't run on Phase 0 CI.
    // {
    //   name: 'chromium',
    //   testDir: './tests/critical',
    //   use: { ...devices['Desktop Chrome'] },
    // },
    // {
    //   name: 'firefox',
    //   testDir: './tests/critical',
    //   use: { ...devices['Desktop Firefox'] },
    // },
    // {
    //   name: 'webkit',
    //   testDir: './tests/critical',
    //   use: { ...devices['Desktop Safari'] },
    // },
  ],

  // Optional: global setup spins up the test container + mock servers.
  // Phase 0: stubbed (the smoke spec hits an already-running container that
  // the CI workflow starts). Phase 1+ will move to an in-test orchestrator.
  // globalSetup: require.resolve('./global-setup'),
  // globalTeardown: require.resolve('./global-teardown'),
});
