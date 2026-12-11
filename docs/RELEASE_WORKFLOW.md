# Release Workflow

How a Fox in the Box release actually happens. Ship-on-demand cadence — typically several releases per day during active development, longer gaps during stabilization.

## Anti-regression rules (NON-NEGOTIABLE)

These five rules govern every release. They came out of the v0.4.7 / v0.5.0 stabilization pass after we'd shipped 7 releases that turned out to be untested.

1. **One large change per release.** Never ship a guardrail scaffold and a UI overhaul in the same version — if something breaks, you need to know which change caused it.
2. **48-hour soak after every tag.** Don't start the next phase for 48 hours. Use the soak to run the smoke checklist on the released binary and watch for user reports. The clock is calendar time, not "wait around" — verification work counts as productive use of the window.
3. **Regression test suite grows with every phase.** Each testing gate's checklist becomes a permanent regression checklist. By v0.8.0 it covers: clean install (3 platforms), onboarding wizard, PII masking, business rules, Llama Guard, UI rendering, Routines CRUD.
4. **Feature flags for everything new.** Every guard, every UI change, every routine is behind a toggle. If something breaks in production, disable it without a release.
5. **Stabilization pass before every minor version bump.** Before tagging x.Y.0 (v0.6.0, v0.7.0, v0.8.0), re-run the full smoke checklist plus all accumulated regression checks.

## Pre-release checklist

Before tagging anything:

- [ ] All issues for this release closed in GitHub
- [ ] PR merged to `main` with all the changes
- [ ] **`qa/SMOKE_CHECKLIST.md` run end-to-end against a fresh container built from `main`**
- [ ] **Playwright `smoke` + `release` ran against the candidate image (the PR build), not `:stable`** — on a bump PR `:stable` is still the pre-bump content, so pointing e2e at it validates the overlay against the old upstream (the #331 trust gap)
- [ ] CHANGELOG entry drafted in concise / sectioned style (see prior releases for tone — `Fixed`/`Added`/`What's next`)

**Memory hard gate (standing rule, established v0.7.60):** any release that changes the memory subsystem (mem0 plugin, embed-server, provider resolution, `/readyz` memory component) must run the real-container smoke with a **real provider key** against the release-candidate image — memory READY line, store/recall round trip, embed-server kill/recovery, keyless OFF state, offline embeddings — and record it in `qa/SMOKE_LOG.md` without a Bypass reason for those steps. Precedent: the v0.7.60 entry (13/14 steps, Anthropic wire path documented-skip). A **webui-only release** (an upstream webui pin bump plus overlay re-anchor, with the memory subsystem untouched) does **not** trigger this gate — the memory hard-gate rows belong to releases that change the memory stack, such as the agent / mem0 cutover.

**CI-enforced release gates (in `release.yml`):** the tag build refuses to publish unless (a) `qa/SMOKE_LOG.md` has a `## vX.Y.Z` entry whose body contains at least one `- [x]` line OR an explicit `Bypass reason:` line (v0.7.15 header gate + v0.7.19 body gate), and (b) `CHANGELOG.md` has a matching `[X.Y.Z]` entry. An empty smoke entry fails the release.

## Cutting a release — two flows

Fox in the Box has two distinct release paths since v0.7.0. Pick based on what changed.

### Flow A — Fox-code release (overlay / Electron / packaging changed)

Use this when overlay code, Electron app, install scripts, container build, or any other Fox-owned code changed. Bumps the FITB version + ships DMG/exe/container/GitHub Release.

Per-release rule: bundle the change with the v0.7.5 pattern — one PR for the code change, a separate companion PR for release mechanics (VERSION + CHANGELOG + smoke row). Keeps reviews focused and lets the release-mechanics PR ride on the code PR's CI verdict.

```bash
# 1. Code PR (already merged at this point — example: PR #314 failover engine)

# 2. Branch for release mechanics
git checkout main && git pull --ff-only
git submodule update --init forks/hermes-webui
git checkout -b release/v0.7.6

# 3. Bump version files + CHANGELOG + smoke-checklist row
echo "0.7.6" > VERSION
# Edit packages/electron/package.json — bump "version" to match
# Refresh packages/electron/package-lock.json so its own version fields
# match (npm install --package-lock-only) — the lock was left stale at
# v0.7.60 and healed later; VERSION + package.json + electron lock bump together
# Edit CHANGELOG.md — add new ## [0.7.6] section at top with prose lead + sections
# Edit qa/SMOKE_CHECKLIST.md — add Section L row + update "Last updated:" line

# 4. Commit + push + PR
git add VERSION packages/electron/package.json packages/electron/package-lock.json CHANGELOG.md qa/SMOKE_CHECKLIST.md
git commit -m "release(v0.7.6): <theme> (release mechanics)"
git push -u origin release/v0.7.6
gh pr create --title "release(v0.7.6): <theme>" --body "..."

# 5. Once CI is green, merge + tag + push tag (the tag push triggers release.yml)
gh pr merge <PR#> --squash
git checkout main && git pull --ff-only
git submodule update --init forks/hermes-webui
git tag -a v0.7.6 -m "v0.7.6 — <theme>"
git push origin v0.7.6
```

The `release.yml` workflow runs automatically on tag push. Its job graph: `build-container.yml` (multi-arch Docker → GHCR) and `build-electron.yml` (signed macOS DMGs + signed Windows exe) run as reusable workflows; `build-deb` (amd64 + arm64, gated on the `ENABLE_DEB` repo variable — set true as of v0.9.0; when false these jobs skip and the Release job's `!cancelled() && !failure()` condition lets the rest of the release proceed without them) feeds `deb-smoke-test` and then `publish-apt` (reprepro → Cloudflare R2 → apt.foxinthebox.io; a failure reds the run); a decoupled `promote-container` job (#550) advances `:vX.Y.Z` and `:stable` from the built index digest independently of the Electron build, with GHCR read-after-write retries on the manifest inspections (#743); the GitHub Release job needs `[wait-for-electron, deb-smoke-test, promote-container]` and publishes the CHANGELOG entry as the body with 7 assets (plus the two `.deb` packages when `ENABLE_DEB` is on); an `sbom` job then attaches `sbom.cdx.json` to the release (called directly — the `release: published` trigger never fires for workflow-published releases).

### Flow B — Option B upstream-only bump (since v0.7.0)

Use this when the only change is bumping a pinned upstream tag in `packages/fox-overlay/versions.toml` (typically via the auto-issue opened by `upstream-watch.yml`). The Fox VERSION does NOT bump; instead, `build-container.yml` auto-retags `:stable` to the new digest after merge.

> **When NOT to use Flow B.** Option B has **no blocking Trivy gate** (the PR scan is non-blocking and runs against the old `:stable`) and performs **no `.deb`/apt rebuild**. Use Flow A (tagged release) when the bump touches security-class patches, boot-path anchors, or any redesign-grade overlay work — otherwise unvetted code reaches `:stable` and bare-metal (`.deb`/apt) users are stranded on the old runtime. See [`docs/architecture/upstream-overlay.md` → "Versioning policy (Option B)"](architecture/upstream-overlay.md#versioning-policy-option-b).

```bash
# 1. Branch + bump
git checkout main && git pull --ff-only
git checkout -b bump/upstream-webui-vX.Y.Z

# 2. Update the submodule pointer
cd forks/hermes-webui && git fetch --tags && git checkout vX.Y.Z && cd ../..
# Update packages/fox-overlay/versions.toml — change `hermes_webui_tag`
# (or `hermes_agent_tag`) and add a history entry under `[meta]`.

# 3. Verify basis is clean
bash packages/fox-overlay/scripts/check-overlay-basis.sh

# 4. Commit + push + PR — PR title MUST start with `bump(upstream):`
git add forks/hermes-webui packages/fox-overlay packages/integration/requirements.lock
git commit -m "bump(upstream): webui vX.Y.W → vX.Y.Z (closes #NNN)"
git push -u origin bump/upstream-webui-vX.Y.Z
gh pr create --title "bump(upstream): webui vX.Y.W → vX.Y.Z (closes #NNN)" --body "..."

# 5. CI runs the Option B diff guard (.github/workflows/option-b-diff-guard.yml)
#    — fails the PR if the diff touches anything outside the allowlist:
#    forks/hermes-agent + forks/hermes-webui submodule pointers, ALL of
#    packages/fox-overlay/ (regenerated patches, retargeted monkey-patches,
#    tests, versions.toml), packages/integration/requirements.lock, and the
#    guard workflow file itself. A real bump (e.g. #740) typically touches
#    all three areas. Once CI is green, squash-merge with the SAME
#    `bump(upstream):` subject — build-container.yml's merge job regexes the
#    commit subject and auto-bumps :stable on match.

gh pr merge <PR#> --squash --subject "bump(upstream): webui vX.Y.W → vX.Y.Z (closes #NNN)"
```

**No tag push, no GitHub Release, no DMG/exe rebuild for Option B.** `:stable` advances; users on the desktop app get the new container content on next launch. The Option B diff guard (since v0.7.5) prevents an unintended Fox-code change from sneaking through under a `bump(upstream):` subject — that protects against the original FITB#122 class of regression.

**Verify the advance actually happened.** The `:stable` auto-bump runs in the merge-push's `build-container.yml` run on `main` — if that run fails (infra flake on checkout, builder outage), the advance is silently skipped while the PR's own CI stays green. A failed or cancelled main-push run now fires a rolling `[main-push]` `ci-health` issue naming the consequences; the fix is `gh run rerun <run-id> --failed` and confirming the merge job completes. This class bit for real on #740 (429 flake → `:stable` served the pre-bump image for ~6 hours).

See [`docs/architecture/upstream-overlay.md` → "Versioning policy (Option B)"](architecture/upstream-overlay.md#versioning-policy-option-b) for the design rationale.

## Release-freeze windows (`.release-freeze` marker)

Some release windows must couple upstream-bump cadence to release cadence: when a merged-but-untagged release change is sitting on `main`, an Option B `bump(upstream):` merge would auto-advance `:stable` from the `:latest` manifest and ship the unreleased change to all container users with no tag, no CHANGELOG, no Release.

### Marker mechanism

- A freeze is declared by committing a **`.release-freeze`** file at the repo root (one line naming the freeze and its lift condition). It lands in the same PR as the change that must not leak via `:stable`.
- The `freeze` job (`Release-freeze guard`) in `.github/workflows/option-b-diff-guard.yml` fails any `bump(upstream):`-titled PR while `.release-freeze` exists **on `origin/main` at run time** — never the PR's stale base. Non-bump PRs skip the job (skipped satisfies the required check).
- Enforcement requires two branch-protection settings on `main` (already applied): both workflow contexts (`guard` and `freeze`) are **required status checks**, and **"require branches to be up to date before merging" (strict)** is on — so a bump PR opened before the freeze landed is forced through a branch update → fresh `freeze` run → sees the marker → fails.

### Checklist ordering during a freeze

The freeze lifts **after the tag, not in the release PR**. Deleting the marker in the release PR itself would open a merge-to-tag gap during which a bump merge could advance `:stable` pre-tag. Order is:

1. **Tag push** (`git push origin vX.Y.Z` → release.yml runs).
2. **Artifact verification** (GitHub Release published, binaries present, container tags advanced — see "Verifying the release" below).
3. **Freeze-lift PR** — `chore: lift vX.Y.Z release freeze`, whose **single change** is deleting `.release-freeze`. The marker deletion is deliberately NOT on the release-PR checklist.

### Squash-subject rule

The guard jobs key on the PR **title**, while the Option B `:stable` auto-advance keys on the **squash-merge commit subject** — which is editable at merge time. Never hand-edit a squash-merge subject to `bump(upstream):` — the subject must match the PR title, and during a freeze window no `bump(upstream):` subject may merge at all.

## Infrastructure asset releases (permanent — never delete)

The **`assets-nomic-embed-v1.5`** prerelease GitHub Release hosts the embedding-model GGUF mirror. It is **permanent infrastructure, not a product release**: every container build (all PRs, both arches, the deb postinst, and every future rebuild of any past tag) curls its `releases/download/` asset URL. Rules:

- **Never delete, rename, or re-tag it** — doing so breaks every container build and every apt install retroactively.
- **Never promote it to a full release** — prerelease status is load-bearing: a non-prerelease would become `/releases/latest` and break electron-updater's update check for the entire deployed desktop fleet.
- Model bumps get a **new** asset tag + prerelease (and a new `embed-model.lock`); the old one stays up for as long as any released tag references it.

## Verifying the release

```bash
# Watch the pipeline
gh run watch --exit-status

# Confirm the 7 assets
gh release view v0.7.60 --json assets -q '.assets[].name'
# Expected: arm64-mac.dmg, arm64-mac.zip, x64-mac.dmg, x64-mac.zip,
#           setup-x64.exe, foxinthebox_X.Y.Z_amd64.deb, foxinthebox_X.Y.Z_arm64.deb
# (release.yml uses fail_on_unmatched_files: true)
```

Then, **on the released binary** (not on local main):

- Download the macOS DMG from the GitHub Release page → install → launch → walk wizard → real chat
- Download the Windows .exe → install on a Windows box → SmartScreen accepts → launch → walk wizard → real chat
- For Linux: `curl -fsSL …/install.sh | bash` on a fresh Ubuntu VM (or Docker-in-Docker container with Docker installed)

Anything fails → file the bug, fix, ship a hotfix patch release. Don't start the next phase until the current release is clean.

## Rollback

If a release ships and is broken in a way the smoke checklist missed:

1. **Don't unpublish the release** (would break auto-update for users who already pulled it). Instead, ship a hotfix x.Y.Z+1 that supersedes it.
2. If the issue is severe (data loss, security), draft a GitHub Security Advisory and pin a notice on the README until the hotfix is out.
3. Update the smoke checklist with the missed scenario so future releases catch it.

### User-side rollback escape hatch (v0.7.5+)

Users stranded by a bad release before a hotfix lands can roll back manually via the `FITB_IMAGE` env override (no Fox-side work needed):

```bash
# install.sh user: roll back to a known-good prior tag
FITB_IMAGE=ghcr.io/fox-in-the-box-ai/cloud:v0.7.5 ./install.sh

# Electron app user (macOS): set the env var before launching
FITB_IMAGE=ghcr.io/fox-in-the-box-ai/cloud:v0.7.5 open -a "Fox in the Box"

# Windows: set FITB_IMAGE as a User environment variable, then relaunch
```

This is a self-service escape hatch — communicate the tag to roll back to in the hotfix's GitHub Release notes if a release goes sideways.

## Where the configuration lives

| Concern                 | File                                                                                                                                                                      |
| ----------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Version source of truth | `VERSION` (repo root)                                                                                                                                                     |
| Electron app version    | `packages/electron/package.json` (must match `VERSION`)                                                                                                                   |
| Container build         | `packages/integration/Dockerfile`                                                                                                                                         |
| Multi-arch CI           | `.github/workflows/build-container.yml`                                                                                                                                   |
| Electron CI             | `.github/workflows/build-electron.yml`                                                                                                                                    |
| Release orchestration   | `.github/workflows/release.yml`                                                                                                                                           |
| Code signing config     | `packages/electron/electron-builder.yml`                                                                                                                                  |
| GitHub secrets needed   | macOS: `CSC_LINK`, `CSC_KEY_PASSWORD`, `APPLE_ID`, `APPLE_APP_SPECIFIC_PASSWORD`, `APPLE_TEAM_ID`. Windows: `AZURE_TENANT_ID`, `AZURE_CLIENT_ID` (OIDC, no client secret) |

## Naming conventions

- **Branches:**
  - `feat/description` — Fox-code feature work
  - `fix/description` — bug fix
  - `docs/description` — docs-only change
  - `release/vX.Y.Z` — release-mechanics PR (Flow A)
  - `bump/upstream-<repo>-vX.Y.Z` — Option B upstream bump (Flow B)
  - `qa/...` — verification work
- **Tags:** `vX.Y.Z` (no `release-` prefix, no underscores)
- **Commit messages:** Conventional Commits (`feat(scope): …`, `fix(scope): …`, `docs(scope): …`, `release(vX.Y.Z): …`, `bump(upstream): …`)
  - The `bump(upstream): …` prefix is **load-bearing**: `build-container.yml`'s merge job regexes the subject line; the Option B diff guard workflow keys off the PR title. Don't use this prefix for anything other than upstream-pin bumps.
- **Co-author lines:** **never** add `Co-authored-by` for AI tools. The repo's git identity must always be a human.

## Release advisories — "clean install recommended" callout

Some release windows carry a known caveat — a class of bug that's known but not yet covered by automated smoke. During those windows, every GitHub Release body gets a callout at the top of the notes telling users to do a clean install instead of upgrading in place.

### When to add the callout

Add the advisory to a release if **any** of these are true:

- Recent release(s) shipped upgrade-path fixes that haven't been verified end-to-end on a real upgrade across the OS matrix (Win11 + macOS + Linux)
- A user has reported an upgrade-in-place failure mode in the last two releases that we haven't reproduced + fixed
- The current `qa/SMOKE_LOG.md` shows two or more consecutive entries with no `[x]` on the upgrade-row checkboxes
- A schema or path change shipped (e.g. v0.7.19's `@fox-in-the-box` → `fox-in-the-box` userData migration) and the migration shim hasn't been validated on a real install with prior data

The callout uses this template (drop in at the top of the release body, immediately after the `# vX.Y.Z — …` title):

```markdown
> **Heads up — clean install recommended.** Until Fox's upgrade path is fully validated end-to-end with automated smoke, the cleanest experience is to use **Tray → Reset Fox completely…** (v0.7.18+) or follow [`docs/RESET.md`](https://github.com/fox-in-the-box-ai/fox-in-the-box/blob/main/docs/RESET.md) before installing this release. This advisory will be removed once the upgrade path is verified across the matrix.
```

Adjust the link/wording for very old releases where the in-app Tray reset isn't available — point at the manual `packages/scripts/clean-windows-desktop.ps1` flow instead.

### When to remove the callout

Drop the advisory from new release notes (and consider editing recently-published ones) once **all** of these hold:

1. A release tagged with a real (non-bypass) `qa/SMOKE_LOG.md` entry where the Section L "upgrade" row checkboxes are all `[x]` on **both Win11 and macOS** (Linux is a stretch goal — drop it from the gate if it becomes a bottleneck)
2. The release immediately following that one ships without anyone needing the cleanup script or Tray Reset as a workaround
3. No new upgrade-path bug has been filed in the two-release window after the criterion-1 release

If a regression resurfaces after the callout is dropped, re-add it for the next two releases and re-evaluate against the criteria.

### How to apply / un-apply

```bash
# Edit a published release's notes — keeps the tag, title, and assets, only changes the body
gh release edit vX.Y.Z --notes-file qa/release-notes/vX.Y.Z.md
```

Maintain the canonical text in `qa/release-notes/vX.Y.Z.md` so the local file matches what's on GitHub. When dropping the advisory, delete the callout block from every still-relevant release's local file + push via `gh release edit` to keep the public copy in sync.

## Related

- [`qa/SMOKE_CHECKLIST.md`](../qa/SMOKE_CHECKLIST.md) — pre-release verification gate
- [`docs/DEV_MODE.md`](DEV_MODE.md) — local development with bind-mounted submodules (separate from release flow)
- [`CHANGELOG.md`](../CHANGELOG.md) — every shipped release with what changed and why
