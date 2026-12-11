#!/usr/bin/env bats
# tests/container/test_playwright_container_contract.bats
# Run: bats tests/container/test_playwright_container_contract.bats
#
# Contract gate (#1023 Cause A): wizard-openrouter-flow.spec.ts reaches into
# the running container with `docker exec` on the name held by
# FITB_TEST_CONTAINER (default `fitb-playwright`). The PR `smoke` job names its
# container `fitb-playwright` — the default — so it passed. The nightly `full`
# job names per-shard containers `fitb-playwright-<shard>` but shipped without
# exporting FITB_TEST_CONTAINER, so every exec targeted the non-existent
# default name and every matrix cell failed, silently, at 04:00 UTC.
#
# This test pins the invariant that let the two harnesses diverge: for every
# job in playwright.yml that runs the smoke project (the project that holds the
# docker-exec spec), the container name the job STARTS (`docker run --name`)
# must equal the name the spec will TARGET (FITB_TEST_CONTAINER if exported,
# else the spec default). A future sharded or renamed job that forgets the
# export fails here instead of in a quiet nightly cron.
#
# Cause B (the intermittent test-isolation race) is out of scope — #1060.

REPO_ROOT="$BATS_TEST_DIRNAME/../.."
WORKFLOW="$REPO_ROOT/.github/workflows/playwright.yml"
SPEC="$REPO_ROOT/qa/playwright/tests/smoke/wizard-openrouter-flow.spec.ts"

# The container name the spec falls back to when FITB_TEST_CONTAINER is unset.
# Pinned here and re-asserted below so a change to the spec default can't
# silently drift away from the name this guard reasons about.
DEFAULT_CONTAINER="fitb-playwright"

# Split playwright.yml's `jobs:` section into one file per job under $2.
# Job headers are the only keys at exactly two-space indent inside `jobs:`.
_split_jobs() {
  local wf="$1" outdir="$2"
  mkdir -p "$outdir"
  awk -v outdir="$outdir" '
    /^jobs:[[:space:]]*$/ { injobs=1; next }
    injobs && /^  [A-Za-z0-9_-]+:[[:space:]]*$/ {
      job=$0; sub(/^[[:space:]]+/, "", job); sub(/:.*/, "", job)
      file=outdir "/" job ".job"
      next
    }
    injobs && file { print > file }
  ' "$wf"
}

# The container name a job starts: the value after `docker run ... --name`,
# with the trailing line-continuation backslash stripped. Preserves any
# ${{ ... }} expression verbatim.
_started_name() {
  grep -- '--name' "$1" | head -n1 \
    | sed -E 's/.*--name[[:space:]]+//; s/[[:space:]]*\\$//'
}

# The container name a job's spec will target: the exported FITB_TEST_CONTAINER
# value if the job sets one, else the spec default.
_targeted_name() {
  if grep -q 'FITB_TEST_CONTAINER:' "$1"; then
    grep 'FITB_TEST_CONTAINER:' "$1" | head -n1 \
      | sed -E 's/.*FITB_TEST_CONTAINER:[[:space:]]*//; s/[[:space:]]*$//'
  else
    printf '%s' "$DEFAULT_CONTAINER"
  fi
}

# Whitespace-stripped (the only in-value spacing is inside ${{ }} expressions,
# which is insignificant) so two syntactically equal names compare equal.
_squish() { printf '%s' "$1" | tr -d '[:space:]'; }

@test "#1023: the spec default container name is still $DEFAULT_CONTAINER" {
  # If this fails, the spec's fallback name changed; revisit every job's
  # --name / FITB_TEST_CONTAINER and this guard's DEFAULT_CONTAINER together.
  run grep -F "process.env.FITB_TEST_CONTAINER || '$DEFAULT_CONTAINER'" "$SPEC"
  [ "$status" -eq 0 ]
}

@test "#1023: every smoke-running job targets the container it starts" {
  local outdir="$BATS_TEST_TMPDIR/jobs"
  _split_jobs "$WORKFLOW" "$outdir"

  local checked=0
  for jf in "$outdir"/*.job; do
    # Only jobs that actually run the smoke project (which holds the
    # docker-exec spec) and start their own named container are in scope.
    grep -Eq 'test:e2e:smoke|--project=smoke' "$jf" || continue
    grep -q 'docker run' "$jf" || continue

    local started targeted
    started=$(_started_name "$jf")
    targeted=$(_targeted_name "$jf")

    # A smoke-running job must start a named container, or the exec has no
    # determinate target.
    [ -n "$started" ]
    [ "$(_squish "$started")" = "$(_squish "$targeted")" ]
    checked=$((checked + 1))
  done

  # Sanity: the PR `smoke` and nightly `full` jobs must both be covered, so a
  # vacuous pass (zero jobs matched) can't hide a broken matcher.
  [ "$checked" -ge 2 ]
}
