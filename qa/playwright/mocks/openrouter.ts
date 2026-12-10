/**
 * OpenRouter mock — browser-side request interception for wizard + chat specs.
 *
 * SCOPE LIMIT (read before using): Playwright `page.route` intercepts requests
 * the BROWSER makes. In Fox's architecture the chat-completion call to
 * openrouter.ai is made SERVER-SIDE by the hermes-gateway process inside the
 * container, not by the browser — so this interceptor does NOT observe the
 * gateway's outbound call. It is wired for (a) any future browser-side direct
 * call and (b) to give the wizard hot-reload spec a concrete harness shape.
 *
 * The real "gateway streams tokens from OpenRouter" assertion needs either the
 * gateway's OpenRouter base URL redirected to a container-reachable mock
 * server, or a real key — that is the manual/hardware gate documented in
 * wizard-openrouter-flow.spec.ts (W8). Until that infra lands, specs assert the
 * deterministic hot-reload observable (the written key is picked up and the
 * provider is live) rather than a server-side round-trip.
 *
 * Returns canned responses keyed off the test's intent.
 */
import { Page } from '@playwright/test';

export type OpenRouterMockScenario =
  | 'happy'
  | 'auth_mismatch' // 401, drives Fox's silent failover (#303 symptom 3)
  | 'quota_exhausted' // 402, surfaces upstream error (Fox does NOT fail over)
  | 'rate_limit' // 429, drives failover when local is ready
  | 'no_response'; // timeout

// A minimal, deterministic chat-completions body. Not a real model response —
// just enough shape for a browser-side consumer to parse without error.
const HAPPY_COMPLETION = {
  id: 'chatcmpl-fitb-mock',
  object: 'chat.completion',
  model: 'openrouter/mock-model',
  choices: [
    {
      index: 0,
      message: { role: 'assistant', content: 'mock-ok' },
      finish_reason: 'stop',
    },
  ],
};

// Canned /models list so a browser-side picker fetch resolves deterministically.
const HAPPY_MODELS = {
  data: [{ id: 'openrouter/mock-model', name: 'Mock Model' }],
};

/**
 * Register intercepts for an OpenRouter scenario on the given page.
 *
 * Only `happy` is implemented today — the failover scenarios depend on the
 * server-side redirect harness that does not exist yet (see the module header).
 * Rather than silently no-op (which would let a spec pass vacuously), the
 * unimplemented scenarios throw so the gap is loud.
 */
export async function mockOpenRouter(
  page: Page,
  scenario: OpenRouterMockScenario,
): Promise<void> {
  if (scenario !== 'happy') {
    throw new Error(
      `mockOpenRouter: scenario "${scenario}" is not implemented yet. Only "happy" ` +
        `is wired. The failover scenarios (auth_mismatch/quota_exhausted/rate_limit/` +
        `no_response) require the server-side gateway base-URL redirect harness — ` +
        `see the module header and wizard-openrouter-flow.spec.ts W8.`,
    );
  }

  await page.route('**/openrouter.ai/**', async (route) => {
    const url = route.request().url();
    if (url.includes('/models')) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(HAPPY_MODELS),
      });
      return;
    }
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify(HAPPY_COMPLETION),
    });
  });
}
