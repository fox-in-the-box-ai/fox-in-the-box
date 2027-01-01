#!/usr/bin/env bats
# tests/container/test_playwright_stateful_specs.bats
# Run: bats tests/container/test_playwright_stateful_specs.bats
#
# Isolation-partition guard (#1097, protecting the #1060 fix). The nightly
# Playwright run is `fullyParallel: true, workers: 4, retries: 0`. Specs that
# mutate GLOBAL state on the single shared Fox instance (re-enter onboarding,
# seed a provider, flip the local-fallback flag, inject a failure) must run in
# the serial `smoke-stateful` project; the read-only `smoke` project depends on
# it and runs AFTER. The partition is declared by basename in STATEFUL_SPECS in
# qa/playwright/playwright.config.ts (see that file's comment block).
#
# The partition is a hand-maintained list, so it silently rots: a NEW spec that
# reaches a state-mutating endpoint but is not added to STATEFUL_SPECS lands in
# the parallel `smoke` lane and re-opens the #1060 race — and nothing fails,
# because the race is intermittent and only on nightly cron. This static guard
# makes that regression fail on the PR instead: for every smoke spec, if it
# POSTs a FORCE_STATEFUL endpoint directly OR transitively through an imported
# `../helpers/*` module, its basename MUST be in STATEFUL_SPECS.
#
# Static parse only (grep/awk, no Docker, no Playwright), a sibling of
# tests/container/test_playwright_container_contract.bats (#1023).
#
# RESOLVED (#1115): hostname-overlay.spec.ts POSTs
# /api/settings/hostname/dismiss-prompt via the onboarding helper — a persisted
# save_settings({"hostname_prompted": True}) write to the SHARED settings store.
# That write is now classified FORCE_STATEFUL below, and hostname-overlay.spec.ts
# is listed in STATEFUL_SPECS, so it runs in the serial lane. The guard's
# mutating universe (/test/, /api/setup/, /api/local-fallback/) is deliberately
# NOT widened to /api/settings/* wholesale: only this specific dismiss-prompt
# write sub-path is classified. The bare GET /api/settings/hostname (read-only,
# used by contract-endpoints-sweep.spec.ts) remains intentionally outside the
# universe.

REPO_ROOT="$BATS_TEST_DIRNAME/../.."
CONFIG="$REPO_ROOT/qa/playwright/playwright.config.ts"
SMOKE_DIR="$REPO_ROOT/qa/playwright/tests/smoke"

# State-mutating endpoints that FORCE a spec into the serial lane. A spec that
# POSTs any of these (directly or via an imported helper) must be in
# STATEFUL_SPECS. Cross-referenced to playwright.config.ts's STATEFUL_SPECS
# comment block — /test/reset is the only call that RE-ENTERS onboarding.
FORCE_STATEFUL=(
  /test/reset
  /test/skip-onboarding
  /test/seed-provider
  /test/inject-failure
  /api/setup/openrouter
  /api/local-fallback/enable
  /api/settings/hostname/dismiss-prompt
)

# Deliberately-permitted convergent writes: these only move onboarding TOWARD
# "complete" and never re-enter it, so a read-only spec (or the onboarding
# helper's defense-in-depth re-skip) may POST them without being forced into
# the serial lane. Cross-referenced to the same config comment block —
# tests/helpers/onboarding.ts POSTs /api/setup/skip on purpose.
CONVERGENT_SAFE=(
  /api/setup/skip
  /api/setup/complete
)

# True if $1 equals any later argument. Used for both endpoint-array membership
# ("${FORCE_STATEFUL[@]}") and allowlist membership (word-split basenames).
_in_list() {
  local needle="$1"
  shift
  local x
  for x in "$@"; do
    [ "$x" = "$needle" ] && return 0
  done
  return 1
}

# True if the path is in this guard's mutating universe: the three prefixes
# whose writes must be classified into exactly one of the arrays above.
_matches_mutating_universe() {
  case "$1" in
    /test/* | /api/setup/* | /api/local-fallback/*) return 0 ;;
    *) return 1 ;;
  esac
}

# Strip JS comments (block /* */ and line //) so commented-out or documented
# call forms never read as real calls. Character-walked rather than regex so a
# `//` or `/*` stays inert — paths in these files are simple literals with no
# `//` inside a string, which keeps this exact.
_strip_comments() {
  awk '
    {
      line = $0; out = ""; i = 1; n = length(line)
      while (i <= n) {
        two = substr(line, i, 2)
        if (inblock) {
          if (two == "*/") { inblock = 0; i += 2 } else { i += 1 }
          continue
        }
        if (two == "/*") { inblock = 1; i += 2; continue }
        if (two == "//") { break }
        out = out substr(line, i, 1); i += 1
      }
      print out
    }
  ' "$1"
}

# POST paths literally reached in one file, from real CALL forms only:
#   api.post('<path>' ...)                       → direct POST
#   postSkippingOnboarding(api, '<path>' ...)    → 2nd arg is POSTed
# The path literal may be single-quoted, double-quoted, or a backtick template
# literal — all three are matched. GET forms (api.get, getSkippingOnboarding)
# and dynamic paths (api.post(path)) are ignored: only a quoted/backticked
# literal immediately after the opening paren matches.
#
# Still unmatched by design (line-by-line scan, no current spec uses either):
#   * MULTILINE calls — api.post(\n  "/test/reset") — the literal is on a
#     different line from `.post(`, so the per-line regex misses it;
#   * ABSOLUTE-URL POSTs — api.post("http://host/test/reset") — the captured
#     value keeps the scheme/host, so it won't match the relative-path arrays
#     or the mutating universe (baseURL is configured separately in the config).
# Widen the matcher here if a spec ever adopts one of these forms.
_post_paths_in_file() {
  local stripped
  stripped="$(_strip_comments "$1")"
  {
    printf '%s\n' "$stripped" | grep -oE "\.post\([[:space:]]*['\"\`][^'\"\`]+" || true
    printf '%s\n' "$stripped" | grep -oE "postSkippingOnboarding\([[:space:]]*api[[:space:]]*,[[:space:]]*['\"\`][^'\"\`]+" || true
  } | sed -E "s/.*['\"\`]//"
}

# `../helpers/<name>` modules imported by a spec (basename, no extension).
_imported_helpers() {
  grep -oE "from[[:space:]]+['\"]\.\./helpers/[A-Za-z0-9_-]+" "$1" 2>/dev/null \
    | sed -E "s#.*/helpers/##" || true
}

# All POST paths a spec reaches directly plus one hop through its imported
# `../helpers/*` modules (helpers/ holds only onboarding.ts today).
_post_paths() {
  local spec="$1" helpersdir h hf helpers
  helpersdir="$(dirname "$spec")/../helpers"
  _post_paths_in_file "$spec"
  helpers="$(_imported_helpers "$spec")"
  for h in $helpers; do
    hf="$helpersdir/$h.ts"
    if [ -f "$hf" ]; then _post_paths_in_file "$hf"; fi
  done
  return 0
}

# STATEFUL_SPECS basenames from the config: the lines between
# `const STATEFUL_SPECS = [` and `];`, with quotes/commas/whitespace and any
# `**/` glob prefix stripped. Tolerant of reformatting and glob prefixes.
_allowlist_basenames() {
  awk '/const STATEFUL_SPECS = \[/{f=1;next} f&&/\];/{f=0} f' "$1" \
    | sed -E "s/[[:space:]\"',]//g; s#^\*\*/##; /^\$/d"
}

# Core guard. Scans every *.spec.ts in $1 against the allowlist parsed from
# config $2. Prints a FAIL line per violation and a trailing SCANNED/STATEFUL
# summary. $3/$4 are the vacuous-pass floors (min specs scanned / min stateful
# detected) so a broken matcher can't pass by matching nothing; negative-test
# fixtures pass 0/0. Returns non-zero if anything failed.
_run_guard() {
  local specs_dir="$1" config="$2" min_specs="${3:-0}" min_stateful="${4:-0}"
  local allow
  allow="$(_allowlist_basenames "$config")"

  local scanned=0 stateful=0 failed=0 spec base paths p is_stateful
  for spec in "$specs_dir"/*.spec.ts; do
    [ -f "$spec" ] || continue
    scanned=$((scanned + 1))
    base="$(basename "$spec")"
    paths="$(_post_paths "$spec")"

    is_stateful=0
    while IFS= read -r p; do
      [ -n "$p" ] || continue
      if _in_list "$p" "${FORCE_STATEFUL[@]}"; then
        is_stateful=1
        if ! _in_list "$base" $allow; then
          echo "FAIL: $base POSTs $p (state-mutating) but is missing from STATEFUL_SPECS"
          failed=1
        fi
      elif _in_list "$p" "${CONVERGENT_SAFE[@]}"; then
        : # deliberately-permitted convergent write — not forced into the lane
      elif _matches_mutating_universe "$p"; then
        echo "FAIL: $base POSTs $p — unclassified mutating endpoint — add it to FORCE_STATEFUL or CONVERGENT_SAFE"
        failed=1
      fi
    done <<< "$paths"

    [ "$is_stateful" -eq 1 ] && stateful=$((stateful + 1))
  done

  if [ "$scanned" -lt "$min_specs" ]; then
    echo "FAIL: vacuous scan — $scanned specs seen, expected >= $min_specs (broken matcher?)"
    failed=1
  fi
  if [ "$stateful" -lt "$min_stateful" ]; then
    echo "FAIL: vacuous scan — $stateful stateful specs detected, expected >= $min_stateful (broken matcher?)"
    failed=1
  fi

  echo "SCANNED=$scanned STATEFUL=$stateful"
  return "$failed"
}

# Write a STATEFUL_SPECS config to $1 whose allowlist is the remaining args
# (basenames). Fixture builder for the negative tests — never touches the real
# config.
_write_config() {
  local out="$1" b
  shift
  {
    echo "const STATEFUL_SPECS = ["
    for b in "$@"; do echo "  \"**/$b\","; done
    echo "];"
  } > "$out"
}

@test "#1097: playwright.config.ts still exposes the STATEFUL_SPECS array this guard parses" {
  # The parser keys off this exact declaration and the two endpoints the arrays
  # mirror. If the config restructures, re-verify FORCE_STATEFUL/CONVERGENT_SAFE
  # and this parser together.
  run grep -F "const STATEFUL_SPECS = [" "$CONFIG"
  [ "$status" -eq 0 ]
  run grep -F "/test/reset" "$CONFIG"
  [ "$status" -eq 0 ]
  run grep -F "/api/setup/skip" "$CONFIG"
  [ "$status" -eq 0 ]
}

@test "#1097: every state-mutating smoke spec is in STATEFUL_SPECS (current tree is clean)" {
  run _run_guard "$SMOKE_DIR" "$CONFIG" 7 5
  echo "$output" # surfaces SCANNED/STATEFUL and any FAIL line on failure
  [ "$status" -eq 0 ]

  # These specs that import helpers/onboarding.ts must NOT be flagged: the helper
  # POSTs only /api/setup/skip (CONVERGENT_SAFE), and hostname-overlay's own
  # /api/settings/hostname/dismiss-prompt write — now FORCE_STATEFUL (#1115) — is
  # covered by its listing in STATEFUL_SPECS. A regression would print a FAIL
  # naming one of them.
  local ro
  for ro in contract-skillset contract-endpoints-sweep hostname-overlay provider-settings; do
    ! grep -q "FAIL.*$ro.spec.ts" <<< "$output"
  done
}

@test "#1097: an allowlist missing a real stateful spec fails, naming it" {
  local cfg="$BATS_TEST_TMPDIR/allowlist-missing.ts"
  # The six other real stateful specs are present; only model-picker is dropped.
  _write_config "$cfg" \
    custom-provider-resolve.spec.ts \
    onboarding-api.spec.ts \
    test-hooks-safety.spec.ts \
    wizard-local-fallback.spec.ts \
    wizard-openrouter-flow.spec.ts \
    wizard-renders.spec.ts
  run _run_guard "$SMOKE_DIR" "$cfg" 0 0
  [ "$status" -ne 0 ]
  grep -q "model-picker.spec.ts" <<< "$output"
}

@test "#1097: a non-allowlisted spec POSTing /test/reset fails" {
  local root="$BATS_TEST_TMPDIR/direct"
  mkdir -p "$root/smoke"
  cat > "$root/smoke/scratch.spec.ts" <<'EOF'
import { test } from '@playwright/test';
test('reaches a stateful endpoint', async ({ request: api }) => {
  await api.post('/test/reset');
});
EOF
  local cfg="$root/config.ts"
  _write_config "$cfg" # empty allowlist
  run _run_guard "$root/smoke" "$cfg" 0 0
  [ "$status" -ne 0 ]
  grep -q "scratch.spec.ts" <<< "$output"
  grep -q "/test/reset" <<< "$output"
}

@test "#1097: a non-allowlisted spec POSTing /test/reset via a backtick literal fails" {
  local root="$BATS_TEST_TMPDIR/backtick"
  mkdir -p "$root/smoke"
  # Same regression as the quoted case, but the path is a template literal —
  # the matcher must see through backticks or this spec slips into the parallel
  # lane undetected.
  cat > "$root/smoke/scratch-backtick.spec.ts" <<'EOF'
import { test } from '@playwright/test';
test('reaches a stateful endpoint via a backtick literal', async ({ request: api }) => {
  await api.post(`/test/reset`);
});
EOF
  local cfg="$root/config.ts"
  _write_config "$cfg" # empty allowlist
  run _run_guard "$root/smoke" "$cfg" 0 0
  [ "$status" -ne 0 ]
  grep -q "scratch-backtick.spec.ts" <<< "$output"
  grep -q "/test/reset" <<< "$output"
}

@test "#1097: a stateful POST added to a shared helper fails ALL importers (transitive)" {
  local root="$BATS_TEST_TMPDIR/transitive"
  mkdir -p "$root/smoke" "$root/helpers"
  # The helper gains a /test/reset POST; the specs themselves POST nothing.
  cat > "$root/helpers/badhelper.ts" <<'EOF'
import type { APIRequestContext } from '@playwright/test';
export async function go(api: APIRequestContext) {
  await api.post('/test/reset');
}
EOF
  cat > "$root/smoke/one.spec.ts" <<'EOF'
import { go } from '../helpers/badhelper';
EOF
  cat > "$root/smoke/two.spec.ts" <<'EOF'
import { go } from '../helpers/badhelper';
EOF
  local cfg="$root/config.ts"
  _write_config "$cfg" # empty allowlist
  run _run_guard "$root/smoke" "$cfg" 0 0
  [ "$status" -ne 0 ]
  grep -q "one.spec.ts" <<< "$output"
  grep -q "two.spec.ts" <<< "$output"
}

@test "#1097: a POST to an unclassified mutating endpoint fails loud" {
  local root="$BATS_TEST_TMPDIR/unclassified"
  mkdir -p "$root/smoke"
  cat > "$root/smoke/frob.spec.ts" <<'EOF'
import { test } from '@playwright/test';
test('reaches an unclassified endpoint', async ({ request: api }) => {
  await api.post('/test/frobnicate');
});
EOF
  local cfg="$root/config.ts"
  _write_config "$cfg" # empty allowlist
  run _run_guard "$root/smoke" "$cfg" 0 0
  [ "$status" -ne 0 ]
  grep -q "unclassified" <<< "$output"
  grep -q "/test/frobnicate" <<< "$output"
}
