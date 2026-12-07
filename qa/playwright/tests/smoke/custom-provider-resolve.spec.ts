/**
 * #992 — Patch 007 custom-provider semantic-drift net.
 *
 * Background (board finding W1-SWE-webui): at v0.52.763 upstream adopted Fox's
 * colon-split fix for 3 of patch 007's 4 hunks, so 007 was REDUCED to a single
 * hunk in `static/ui.js::_findModelInDropdown`. Upstream also introduced an
 * endpoint-style `@custom:<host>:<port>` custom-provider slug. The reduced patch
 * derives the explicit provider via the shared `_providerFromModelValue` parser
 * instead of a blind slice, because:
 *   - `@openrouter:org/model:free` must resolve to the provider `openrouter`
 *     (a `lastIndexOf(':')` slice would wrongly yield `openrouter:org/model`);
 *   - `@custom:host:port` must preserve the endpoint carve-out (a
 *     `lastIndexOf(':')` slice would wrongly yield `custom:host`, breaking the
 *     model-picker rehydration path for endpoint-style custom providers).
 * This is the SEMANTIC-DRIFT TRAP: a blind re-anchor passes git-apply and unit
 * tests but regresses custom providers in the field. This spec is the net.
 *
 * LOCAL LOGIC-CHECK GAP (documented per the task): the target functions live in
 * the `forks/hermes-webui` submodule, which is NOT checked out in this worktree,
 * so `_providerFromModelValue`'s exact return and global scope could not be
 * confirmed here — only logic-checked against the 007 patch diff + versions.toml
 * notes. The assertions below are written to hold under either plausible return
 * contract (bare `custom` vs endpoint-qualified `custom:host:port`) and to catch
 * the exact `lastIndexOf` regression the reduction must not reintroduce. Full
 * runtime validation happens in CI against the CANDIDATE image (per the #331 /
 * D6 lesson — NOT against :stable, which still carries the old webui).
 */
import { expect, request, test } from '@playwright/test';

// ── Served-artifact check: the reduced 007 hunk landed in the shipped ui.js ──
// Deterministic and scope-independent — asserts on the actual served JS text.
test.describe('#992 — patch 007 served ui.js', () => {
  test('/static/ui.js derives the provider via _providerFromModelValue (not a blind slice)', async ({
    baseURL,
  }) => {
    const api = await request.newContext({ baseURL });
    const res = await api.get('/static/ui.js');
    expect(
      res.status(),
      '/static/ui.js must be served (200) — it is upstream static, whitelisted from the ' +
        'onboarding redirect. A non-200 means the served path drifted.',
    ).toBe(200);

    const body = await res.text();

    // The patch's new provider-derivation line must be present.
    expect(
      body.includes('_providerFromModelValue(rawModel)'),
      'ui.js is missing `_providerFromModelValue(rawModel)` — patch 007 did not apply, ' +
        'or upstream changed _findModelInDropdown and the single remaining hunk silently ' +
        'failed to re-anchor.',
    ).toBe(true);

    // The upstream symbol the patch depends on must exist (definition + the
    // patched call site => at least two occurrences). If upstream renamed or
    // removed it, the patched call would ReferenceError at runtime in the
    // field; catching it here keeps that drift out of a release.
    const occurrences = body.split('_providerFromModelValue').length - 1;
    expect(
      occurrences,
      '`_providerFromModelValue` must be defined by upstream AND referenced by the patch ' +
        '(>=2 occurrences). Fewer means the shared parser was renamed/removed upstream — ' +
        'the 007 semantic-drift trap.',
    ).toBeGreaterThanOrEqual(2);

    // The regression-prone blind slice the reduction replaced must be gone.
    expect(
      body.includes('rawModel.lastIndexOf'),
      'ui.js still contains the `rawModel.lastIndexOf(...)` slice — this is the exact blind ' +
        'slice that regresses endpoint-style `@custom:host:port` providers. The 007 reduction ' +
        'must route through _providerFromModelValue instead.',
    ).toBe(false);
  });
});

// ── Runtime behavioral check: endpoint-style custom slugs resolve correctly ──
// Assumes upstream's bundler-free `static/ui.js` is a classic script, so its
// top-level functions are reachable on `window` (unverified locally — submodule
// absent; see the file header). A timeout here means either patch 007 did not
// apply or ui.js became a module (functions no longer global) — both are drift
// worth failing loudly on.
test.describe('#992 — patch 007 runtime provider resolution', () => {
  test('@custom:host:port resolves to the custom provider, not a truncated slice', async ({
    page,
    baseURL,
  }) => {
    const api = await request.newContext({ baseURL });
    await api.post('/test/reset');
    await api.post('/test/skip-onboarding');

    await page.goto('/');
    await page.waitForFunction(
      () =>
        typeof (window as unknown as Record<string, unknown>)._providerFromModelValue ===
        'function',
      undefined,
      { timeout: 10000 },
    );

    const resolved = await page.evaluate(() => {
      const fn = (window as unknown as Record<string, (v: string) => unknown>)
        ._providerFromModelValue;
      return {
        openrouter: String(fn('@openrouter:anthropic/claude-3.5-sonnet:free')),
        custom: String(fn('@custom:127.0.0.1:11434')),
      };
    });

    // Multi-colon OpenRouter slug resolves to the provider only.
    expect(
      resolved.openrouter.toLowerCase(),
      '@openrouter:org/model:free must resolve to provider `openrouter`. Anything else ' +
        '(e.g. `openrouter:anthropic/claude-3.5-sonnet`) means a lastIndexOf-style slice crept back.',
    ).toBe('openrouter');

    // Endpoint-style custom slug still identifies the custom provider...
    expect(
      resolved.custom.toLowerCase().startsWith('custom'),
      '@custom:127.0.0.1:11434 must still resolve to the custom provider.',
    ).toBe(true);

    // ...and is NOT truncated to the `lastIndexOf(':')` result — the precise
    // regression the 007 reduction must not reintroduce. Holds whether the
    // parser returns bare `custom` or the endpoint-qualified `custom:127.0.0.1:11434`.
    expect(
      resolved.custom,
      '@custom:127.0.0.1:11434 resolved to `custom:127.0.0.1` — the port was sliced off by a ' +
        'blind lastIndexOf(":"). Endpoint-style custom providers are broken; this is the ' +
        '007 semantic-drift regression.',
    ).not.toBe('custom:127.0.0.1');
  });
});
