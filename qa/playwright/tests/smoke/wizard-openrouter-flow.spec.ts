/**
 * #992 — Wizard OpenRouter-key flow (W4/W5/W8/W9).
 *
 * The OpenRouter key submission is the PRIMARY first-run config path and until
 * now had NO e2e coverage — only pytest + the manual SMOKE_CHECKLIST (board
 * finding W1-QA-B coverage gap #1). This spec is the permanent net for the
 * handle_setup_openrouter -> _write_env_key path in
 * packages/fox-overlay/fox_overlay/webui_modules/onboarding.py.
 *
 * These assertions exercise the re-anchored v0.52.763 overlay. Per the #331
 * lesson (W1-QA-B / D6), they are only meaningful when CI runs them against the
 * CANDIDATE image built on the PR — running against :stable validates the OLD
 * webui. The candidate-image wiring is tracked separately (Track A PR CI);
 * this file is the test content.
 *
 * Container-backed: the W4 persistence check uses `docker exec` against the
 * running container (named by FITB_TEST_CONTAINER, default `fitb-playwright`
 * per the CI harness). Full e2e runs in CI once the stack assembles.
 */
import { execFileSync } from 'node:child_process';
import { expect, request, test } from '@playwright/test';
import { getSkippingOnboarding } from '../helpers/onboarding';
import { mockOpenRouter } from '../../mocks/openrouter';

// Synthetic, non-secret test key. Deterministic so failures are reproducible.
// It is never a real credential; it only has to satisfy the sk- prefix guard.
const TEST_KEY = 'sk-or-v1-fitbtestkey000000000000000000000000';

/**
 * Read /data/config/hermes.env out of the running container.
 *
 * Returns the raw file text. Callers MUST assert on a boolean derived from it
 * and MUST NOT interpolate the content into an assertion message or log — the
 * file holds a provider secret (#899 writes it 0600 for the same reason).
 */
function readHermesEnv(): string {
  const container = process.env.FITB_TEST_CONTAINER || 'fitb-playwright';
  return execFileSync('docker', ['exec', container, 'cat', '/data/config/hermes.env'], {
    encoding: 'utf8',
  });
}

// ── W4 — happy path: key validates, persists to hermes.env ──────────────────
test.describe('#992 W4 — OpenRouter key happy path', () => {
  test('POST /api/setup/openrouter with a valid key returns {ok:true}', async ({ baseURL }) => {
    const api = await request.newContext({ baseURL });
    const resetRes = await api.post('/test/reset');
    expect(resetRes.status(), '/test/reset must return 200 — CI sets FITB_TEST_MODE=1').toBe(200);

    // /api/setup/* is in the onboarding whitelist, so it never 302s — a direct
    // POST with maxRedirects:0 is correct here (no getSkippingOnboarding needed).
    const res = await api.post('/api/setup/openrouter', {
      data: { key: TEST_KEY },
      maxRedirects: 0,
    });
    expect(
      res.status(),
      'POST /api/setup/openrouter must return 200 for a valid key (never a 302 or 500).',
    ).toBe(200);
    const body = await res.json();
    expect(body, 'a valid key must yield {ok:true}').toHaveProperty('ok', true);
  });

  test('a validated key is persisted to /data/config/hermes.env', async ({ baseURL }) => {
    const api = await request.newContext({ baseURL });
    await api.post('/test/reset');

    const res = await api.post('/api/setup/openrouter', {
      data: { key: TEST_KEY },
      maxRedirects: 0,
    });
    expect(res.status()).toBe(200);
    expect((await res.json()).ok).toBe(true);

    // Presence check only — the value is a secret and is never logged.
    const hasKeyLine = readHermesEnv().includes('OPENROUTER_API_KEY=');
    expect(
      hasKeyLine,
      '/data/config/hermes.env must contain an OPENROUTER_API_KEY= line after a ' +
        'successful setup. If false, _write_env_key() did not persist the key — check ' +
        'HERMES_ENV_PATH and the onboarding.py write path.',
    ).toBe(true);
  });
});

// ── W5 — #899 validation net: bad keys yield {ok:false}, never a 500 ────────
// Each case maps to a handle_setup_openrouter guard branch. The regression this
// prevents (#899): a malformed key reaching the writer, injecting extra env
// lines or 500-ing instead of returning a clean validation error.
test.describe('#992 W5 — OpenRouter key validation (#899 regression net)', () => {
  const cases: { name: string; key: string }[] = [
    { name: 'empty key', key: '' },
    { name: 'key not starting with sk-', key: 'pk-live-not-an-openrouter-key' },
    { name: 'key longer than 512 chars', key: 'sk-' + 'a'.repeat(520) },
    // Embedded newline survives str.strip() and would inject an extra env line.
    { name: 'key with an embedded control character', key: 'sk-or-v1-abc\ndef' },
  ];

  for (const { name, key } of cases) {
    test(`${name} returns {ok:false} with an error (NOT 500)`, async ({ baseURL }) => {
      const api = await request.newContext({ baseURL });
      await api.post('/test/reset');

      const res = await api.post('/api/setup/openrouter', {
        data: { key },
        maxRedirects: 0,
      });

      // The #899 contract: validation failures are handled, not crashed.
      expect(
        res.status(),
        `invalid key (${name}) must NOT 500 — handle_setup_openrouter returns a ` +
          `validation error dict that j() writes as 200.`,
      ).not.toBe(500);
      expect(res.status(), `invalid key (${name}) must return 200`).toBe(200);

      const body = await res.json();
      expect(body, `invalid key (${name}) must yield ok:false`).toHaveProperty('ok', false);
      expect(
        typeof body.error,
        `invalid key (${name}) must carry a string error for the wizard to surface`,
      ).toBe('string');
      expect(body.error.length, `invalid key (${name}) error must be non-empty`).toBeGreaterThan(0);
    });
  }
});

// ── W8 — hot-reload: the wizard's key goes live without a container restart ──
test.describe('#992 W8 — OpenRouter key hot-reload', () => {
  test('after a successful setup, the OpenRouter provider is live in the registry', async ({
    baseURL,
  }) => {
    const api = await request.newContext({ baseURL });
    await api.post('/test/reset');

    const setup = await api.post('/api/setup/openrouter', {
      data: { key: TEST_KEY },
      maxRedirects: 0,
    });
    expect(setup.status()).toBe(200);
    expect((await setup.json()).ok).toBe(true);

    // The deterministic hot-reload observable: the wizard's chosen provider is
    // present in the registry that the chat picker + gateway consume, without
    // recreating the container. /api/providers is not whitelisted, so route it
    // through the shared onboarding helper (#779) to survive parallel resets.
    const res = await getSkippingOnboarding(api, '/api/providers');
    expect(res.status(), '/api/providers must return 200').toBe(200);
    const body = await res.json();
    const openrouter = (body.providers || []).find(
      (p: { id?: string; provider?: string }) =>
        (p.id || '').toLowerCase() === 'openrouter' ||
        (p.provider || '').toLowerCase() === 'openrouter',
    );
    expect(
      openrouter,
      'OpenRouter must appear in /api/providers after setup. The wizard is ' +
        'OpenRouter-required; if this is undefined the provider registry did not ' +
        'pick up the configured provider.',
    ).toBeDefined();
  });
});

// Real end-to-end routing — a chat message that actually streams tokens from
// OpenRouter — is a MANUAL/HARDWARE gate, not an automated CI assertion:
//   1. The gateway's OpenRouter call is server-side (inside the container).
//      Playwright `page.route` intercepts browser-side requests only, so it
//      cannot observe or mock the gateway's outbound call (see
//      mocks/openrouter.ts). A true mock-based assertion needs the gateway's
//      OpenRouter base URL redirected to a container-reachable mock server —
//      infra that does not exist yet.
//   2. A real round-trip needs a real OpenRouter key and network egress.
// The block below wires the browser-side mock harness so the skeleton is
// executable the moment the base-URL-redirect infra lands; it stays skipped
// until then. Unskip with the ticket that adds the server-side redirect.
test.describe.skip('#992 W8 — real OpenRouter routing (manual/hardware + mock-redirect gate)', () => {
  test('a chat send routes through OpenRouter and hits the mock', async ({ page, baseURL }) => {
    const api = await request.newContext({ baseURL });
    await api.post('/test/reset');
    await api.post('/api/setup/openrouter', { data: { key: TEST_KEY }, maxRedirects: 0 });
    await api.post('/test/skip-onboarding');

    await mockOpenRouter(page, 'happy');
    await page.goto('/');

    // Placeholder for the real send + assert-mock-hit once the gateway base-URL
    // redirect harness exists. Intentionally left for that ticket so this skip
    // is a real skeleton, not a stub that would pass vacuously.
  });
});

// ── W9 — skip hatch: skip unlocks the UI and collects no key ────────────────
test.describe('#992 W9 — onboarding skip hatch', () => {
  test('POST /api/setup/skip returns {ok:true, skipped:true}', async ({ baseURL }) => {
    const api = await request.newContext({ baseURL });
    await api.post('/test/reset');

    const res = await api.post('/api/setup/skip', { data: {}, maxRedirects: 0 });
    expect(res.status(), '/api/setup/skip must return 200').toBe(200);
    const body = await res.json();
    expect(body, 'skip must report ok:true').toHaveProperty('ok', true);
    expect(body, 'skip must report skipped:true').toHaveProperty('skipped', true);
    // The skip handler (handle_setup_skip -> _mark_onboarding_complete) collects
    // no API key — it only flips the onboarding-complete flags. No OPENROUTER
    // key is written by this path (verified against onboarding.py).
  });

  test('after skip, / serves the app instead of redirecting to /setup', async ({ baseURL }) => {
    const api = await request.newContext({ baseURL });
    await api.post('/test/reset');

    // getSkippingOnboarding re-skips before each attempt, so a parallel worker's
    // /test/reset landing between our skip and our GET / can't flake this: once
    // skip has flipped onboarding complete, / returns 200 (the app) rather than
    // a 302 to /setup. That non-redirect is the unlock proof.
    const res = await getSkippingOnboarding(api, '/');
    expect(
      res.status(),
      'GET / must return 200 after skip — a 302 would mean the skip did not unlock ' +
        'the onboarding redirect.',
    ).toBe(200);
  });
});
