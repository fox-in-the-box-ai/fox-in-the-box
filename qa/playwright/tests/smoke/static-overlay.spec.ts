/**
 * Phase 1 spec — static-overlay assets are served.
 *
 * Phase 2 of the v0.6.0 migration shipped `HERMES_WEBUI_EXTENSION_*` env
 * vars so upstream's webui serves Fox's static assets from
 * `packages/fox-overlay/webui_static/` at `/extensions/*`. If those env
 * vars aren't set correctly OR if the assets weren't COPYd into the
 * image, every Fox-skinned UI element regresses to the default upstream
 * look — visible to users immediately on chat load.
 *
 * This spec hits a sample of overlay assets and asserts each loads. Not
 * exhaustive (Phase 2 spec #266 will sweep the full asset manifest);
 * just enough to catch the env-var-unset / Dockerfile-COPY-missing
 * regressions.
 */
import { test, expect, request } from '@playwright/test';

const OVERLAY_ASSETS = [
  // CSS — proves stylesheet serving works
  '/extensions/fox-in-the-box.css',
  // JS — proves script serving works
  '/extensions/fox-overlay.js',
];

test.describe('Phase 1 — static-overlay assets', () => {
  for (const path of OVERLAY_ASSETS) {
    test(`${path} served at /extensions/`, async ({ baseURL }) => {
      const api = await request.newContext({ baseURL });
      const res = await api.get(path);

      expect(
        res.status(),
        `${path} returned ${res.status()} — expected 200. ` +
          `Either the Dockerfile didn't COPY webui_static/, or ` +
          `HERMES_WEBUI_EXTENSION_DIR isn't set on supervisord's hermes-webui block.`,
      ).toBe(200);

      const body = await res.text();
      expect(body.length, `${path} body is empty`).toBeGreaterThan(0);
    });
  }
});

// #992: model-picker-filter.js was RETIRED in the v0.52.763 re-anchor (#304 —
// git-rm'd and dropped from the injection list; upstream now filters the picker
// natively). Pin the retirement: the asset must now 404, not 200.
test.describe('Phase 1 — static-overlay retired assets (#304)', () => {
  test('/extensions/model-picker-filter.js is no longer served (retired in #304)', async ({
    baseURL,
  }) => {
    const api = await request.newContext({ baseURL });
    const res = await api.get('/extensions/model-picker-filter.js');
    expect(
      res.status(),
      '/extensions/model-picker-filter.js must 404 — it was retired in the v0.52.763 ' +
        're-anchor (#304). A 200 means the asset or its injection crept back.',
    ).toBe(404);
  });
});

// #1014: chat-model-preselect.js was RETIRED — upstream v0.52.763 now owns the
// fresh-boot model preselect natively (boot.js passes preferProfileDefaultOnFreshBoot,
// and _ensureModelOptionInDropdown injects the default even when it matches no
// group), so the 96-line overlay is redundant. Pin the retirement: the asset
// must now 404, not 200.
test.describe('Phase 1 — static-overlay retired assets (#1014)', () => {
  test('/extensions/chat-model-preselect.js is no longer served (retired in #1014)', async ({
    baseURL,
  }) => {
    // Channel-scope (#1109): unlike #304 (which shipped inside the webui
    // that :stable tracks), #1014 was a main-only overlay removal. :stable
    // lags under Option-B versioning and still serves this asset, so the
    // pin can only hold on the candidate image until a :stable rebuild.
    test.skip(process.env.FITB_IMAGE_CHANNEL === 'stable', 'chat-model-preselect.js was retired by a main-only overlay change (#1014) that :stable has not rebuilt to carry yet; assert on the candidate image only until a :stable rebuild ships #1014.');
    const api = await request.newContext({ baseURL });
    const res = await api.get('/extensions/chat-model-preselect.js');
    expect(
      res.status(),
      '/extensions/chat-model-preselect.js must 404 — it was retired in #1014 (upstream ' +
        'now preselects the model on fresh boot). A 200 means the asset or its injection crept back.',
    ).toBe(404);
  });
});
