# Upstream Overlay Strategy

Fox wraps upstream Hermes WebUI and Hermes Agent via static patches
(`packages/fox-overlay/patches/`) applied at Docker image build time.
Some of these patches fix general-purpose bugs that affect all Hermes
users, not just Fox. This document defines when and how to push those
fixes upstream.

## Two patch classes, two workflows

The overlay carries two mechanically different kinds of patch, and they are
maintained by two different tools. Confusing them is the most common refresh
mistake.

- **Static patches** (`packages/fox-overlay/patches/{agent,webui}/*.patch`)
  are quilt-style unified diffs applied with `git apply` at image-build time.
  Refresh them with `packages/fox-overlay/scripts/regen-patch.sh`, which
  re-anchors the diff context against the current submodule pin. Verify each
  with `git apply --check`, and gate the whole series in CI with
  `packages/fox-overlay/scripts/check-overlay-basis.sh`. A failed `--check`
  fails the build loud.

- **Runtime anchors** are the source-text string literals inside
  `fox_overlay/webui_patches/*.py` (and the agent plugins) that
  `substitute_function` / `substitute_method` match against upstream source at
  import time. These are **hand-edited** — `regen-patch.sh` cannot touch them,
  because they are not diffs; they are the exact upstream text the monkey-patch
  searches for. Verify them with `packages/fox-overlay/scripts/validate-overlay.sh`
  smoke, which boots the image and asserts every anchor resolves exactly once
  (a count of 0 is a fail-loud `AssertionError` at bootstrap).

**Do not run `regen-patch.sh` expecting it to fix a runtime anchor.** When
upstream changes a line a monkey-patch anchors on — e.g. the config-cache
eviction gate — edit the string literal in `webui_patches/*.py` by hand, then
re-run `validate-overlay.sh`.

## Decision flow: overlay-only vs upstream PR

For every new or modified overlay patch, ask:

1. **Is this Fox-specific?** Branding, Fox UI, Fox-Docker integration,
   onboarding wizard, dispatcher hooks → **overlay-only**. Stop here.

2. **Is this a bug fix or improvement any Hermes user would benefit
   from?** Colon-split parsing, CSP fixes, provider fallback logic,
   model picker deduplication → **upstream candidate**. Continue.

3. **Does upstream already have an open issue or PR for this?**
   - Yes → link to it from the Fox PR; comment on the upstream issue
     with your fix approach. If the upstream PR is stale (>30 days no
     review), consider filing a fresh PR with a clean reproduction.
   - No → file a new upstream issue + PR. Reference it in the Fox
     overlay patch header.

4. **File the upstream PR within 2 weeks** of merging the Fox overlay
   patch. Apply the `upstream-candidate` label at merge time; the
   quarterly sweep catches any that slip past the 2-week window. The
   Fox overlay is the temporary carrier; the upstream PR is the path
   to retirement.

## Workflow

```
Fox overlay patch merged
        │
        ▼
  Fox-specific? ──yes──▶ overlay-only (no upstream action)
        │
       no
        │
        ▼
  File upstream PR within 2 weeks
        │
        ▼
  Add `upstream-candidate` label to Fox issue/PR
  Add "Upstream-PR: <url>" to the Fox PR description
        │
        ▼
  ┌─────────────────────────────────┐
  │ Monitor upstream PR (quarterly) │
  │                                 │
  │  • Merged → file Fox retirement │
  │    issue; drop overlay on next  │
  │    upstream bump                │
  │                                 │
  │  • Rejected → close upstream    │
  │    PR with reason; overlay      │
  │    stays permanent              │
  │                                 │
  │  • Stale (>90 days) → ping or   │
  │    re-file with updated context │
  └─────────────────────────────────┘
```

## Detecting upstream bugs during patch refresh

When refreshing patches for a new upstream version (`bump(upstream):`):

1. **Patch applies cleanly** → no action needed.
2. **Patch conflicts** → inspect the upstream diff:
   - If upstream changed the surrounding code but didn't fix the
     underlying bug → refresh the patch context, keep the fix.
   - If upstream independently fixed the same bug → reduce or drop the
     patch hunks that are now redundant. Document in the PR which hunks
     were retired and why.
3. **Patch becomes smaller** → check whether the remaining hunks are
   still upstream-relevant or now Fox-specific. Update the
   `upstream-candidate` label accordingly.

### Semantic-drift check

A patch can pass `git apply --check` **and** its unit tests and still be
wrong: the surrounding upstream code may have changed meaning while the
anchored lines stayed textually compatible. A clean apply is necessary, not
sufficient.

The canonical example is patch 007 at the v0.52.763 bump. Upstream added a
`@custom:host:port` form to the model-value parser. A blind re-anchor of the
remaining `_findModelInDropdown` site to a plain `indexOf(':')` split applies
cleanly and passes the unit suite, but **regresses endpoint-style custom
providers** — the colon in `host:port` gets split as if it were the model-ID
separator. The correct re-anchor routes the site through
`_providerFromModelValue` so the carve-out is honored. When a refresh touches
parsing, auth, or routing logic, re-read the upstream diff for meaning, not
just for whether the patch lands.

### Candidate-image e2e

Semantic drift that unit tests miss is caught by end-to-end tests — but only
if they run against the right image. The e2e harness historically targeted
`ghcr.io/fox-in-the-box-ai/cloud:stable`, which during a bump PR is still the
**pre-bump** webui. The PR's own e2e therefore validated the overlay against
the old webui; new behavior was only exercised after the merge advanced
`:stable`. This shipped #331 broken for six releases.

Rule: on a bump PR, build the candidate image and point Playwright at it
(`PLAYWRIGHT_BASE_URL=http://127.0.0.1:8801`), not at `:stable`. The candidate
image is the thing under review; `:stable` is not.

## Quarterly sweep

Every quarter (or every 3 upstream bumps, whichever comes first):

1. List all issues/PRs with the `upstream-candidate` label.
2. For each, check the upstream PR status:
   - Merged upstream → file retirement issue, schedule patch drop.
   - Open and active → no action.
   - Stale → ping or re-file.
   - Rejected → remove `upstream-candidate` label, document reason.
3. Review recent overlay patches for any new upstream candidates that
   were missed.

## Historical examples

**Patches 007/008 (colon-split fix):** Fox carried a 4-hunk fix for
model ID colon-split parsing bugs in `ui.js` and `routes.py`. In
upstream v0.51.421, Hermes independently fixed
`_normalizeConfiguredModelKey` — one of the four affected call sites —
and patch 007 was reduced from 4 hunks to 3 during the v0.51.475 bump
(the fourth site, in `routes.py`, was covered by patch 008). At the
v0.52.763 bump upstream adopted the fix for the remaining shared sites:
patch 007 reduces to a **single** site (`_findModelInDropdown` in
`ui.js`), and patch 008 retires entirely (superseded by upstream #6722).
See "Retirement worked example" below.

This validates the strategy: upstream does fix shared bugs
independently, and carrying the overlay in the interim is the correct
interim measure. The retirement workflow (detect during bump → reduce
patch → eventually drop) works as designed.

## Retirement worked example

The v0.52.763 refresh produced two textbook retirements — one static, one
runtime.

**Patch 008 (static, `routes.py` colon-split) — fully superseded.** Upstream
#6722 fixed the same parsing bug in `routes.py` directly, so patch 008 no
longer has anything to add: every line it changed is now the upstream default.
Retirement steps: (1) drop the patch file from the `patches/webui/` series and
its `series` index; (2) confirm the series still applies clean with
`check-overlay-basis.sh`; (3) file the Fox retirement issue referencing
upstream #6722; (4) note the drop in the bump PR.

**`auth_body_drain` (runtime monkey-patch) — superseded and harmful.** Upstream
added a native `check_auth_or_close` that arms `close_connection` only when the
request actually declares a body (`request_declares_body()`), and the server now
calls it on the auth-failure path. Fox's `auth_body_drain` wrap armed the close
**unconditionally** — so carrying it forward would **re-introduce** the
body-less over-close bug upstream just fixed. Retirement steps: (1) drop
`auth_body_drain` from `webui_patches/apply_all()` and remove the module; (2)
keep the sibling `auth` (`check_auth`) substitution — it still intercepts
correctly via the module-global lookup even through upstream's new
`check_auth_or_close` indirection; (3) re-run `validate-overlay.sh` to confirm
the remaining anchors resolve; (4) file the retirement issue.

A superseded patch that is merely redundant can wait for the next bump; one
that is **actively harmful** — it re-introduces a bug upstream already fixed —
retires in the same bump that surfaces it.

## Versioning policy (Option B)

Since v0.7.0 the Fox version number tracks **Fox-owned code only**. A release
that changes nothing but a pinned upstream tag does not bump the Fox version;
instead the container `:stable` tag is re-pointed at the new build. This is
"Option B".

Rationale: the Fox version answers "what Fox code is running", not "what
upstream is bundled". Bundled-upstream pins are recorded in
`packages/fox-overlay/versions.toml` (the single source of truth), so a pure
pin advance is observable there without inflating the Fox version or forcing a
desktop (DMG/exe) rebuild — desktop apps pull `:stable` at runtime and pick up
the new container content on next launch. A pin advance alone keeps Fox on the
v0.7.x line even across a large upstream jump; it is not a minor-version
(breaking-change) signal.

**When Option B is the wrong vehicle.** The container-only path has **no
blocking Trivy gate** (the PR scan is non-blocking and runs against the old
`:stable`) and **skips the `.deb`/apt rebuild** (bare-metal installs bundle the
overlay + lock and only rebuild on a release tag). An Option B bump that carries
security-class patches, boot-path anchor changes, or any redesign-grade overlay
work would ship unvetted to `:stable` and leave `.deb`/apt users stranded on the
old runtime. Ship those through a tagged `vX.Y.Z` release (Flow A), whose tag
path runs the blocking release Trivy gate against the real released digest and
rebuilds `.deb`/apt. See [`docs/RELEASE_WORKFLOW.md`](../RELEASE_WORKFLOW.md)
for the two flows.

## Credential-scrub rule for overlay-written secrets

Patches that write provider credentials — the patch-010 class
(bedrock-settings credentials) — must honor upstream's credential-scrub set.
Upstream maintains the canonical list of provider credential env vars
(`_PROVIDER_CREDENTIAL_ENV_VARS`) and unions it into the scrub applied to the
probe / usage subprocess environment, so those values never leak into a child
process.

Rules for an overlay credential-writing patch:

- Write credentials under the **exact canonical env-var names** upstream already
  scrubs (for Bedrock: `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`,
  `AWS_SESSION_TOKEN`, `AWS_BEARER_TOKEN_BEDROCK`). A name upstream doesn't
  recognize is a name it won't scrub.
- Write them into the provider profile `.env` only — **never** into
  `os.environ`.
- Add a negative test asserting none of those names appear in the scrubbed
  subprocess environment.

When a bump moves these files (patch 010 spans the most-churned settings and
provider modules), re-verify every credential name is still in the upstream
scrub set before shipping. A clean `git apply` does not prove the scrub still
covers the vars — this is a secret-leak-class check, not a diff check.

## Labels

- **`upstream-candidate`** — applied to Fox issues/PRs where the
  underlying fix is upstream-relevant and should be filed as an
  upstream PR.
