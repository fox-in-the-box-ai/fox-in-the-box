#!/usr/bin/env bats
# tests/container/test_preflight_soul.bats
# Run: bats tests/container/test_preflight_soul.bats
#
# Bare-metal parity gate for the Fox SOUL seed (#1039 Wave 3, mirroring the
# container #1045(B)). The .deb boots via foxinthebox.service → preflight.sh →
# supervisord and NEVER through entrypoint.sh, so preflight.sh must carry the
# same fail-loud, seed-if-absent SOUL logic as the container entrypoint. These
# cover the no-root cases; the chown happy-path (hermes dir + seeded file handed
# to the foxinthebox user) needs a real user and is exercised by the CI .deb
# boot smoke in tests/container/test_deb_install.sh.

PREFLIGHT="$BATS_TEST_DIRNAME/../../packages/install-core/preflight.sh"

# ---------------------------------------------------------------------------
# Source-text gates — fail if the bare-metal SOUL seed / ownership is reverted.
# ---------------------------------------------------------------------------

@test "#1039 source-text: preflight aborts when the SOUL source is missing (overlay enabled)" {
  run grep -F 'ERROR: Fox SOUL.md missing at $_fox_soul_src' "$PREFLIGHT"
  [ "$status" -eq 0 ]
}

@test "#1039 source-text: preflight SOUL seed stays seed-if-absent (never clobbers a user SOUL)" {
  run grep -F 'if [ ! -f "$_fox_soul_dest" ]; then' "$PREFLIGHT"
  [ "$status" -eq 0 ]
}

@test "#1039 source-text: preflight chowns the hermes dir to foxinthebox (gateway writes there)" {
  run grep -F 'chown -R foxinthebox:foxinthebox "$DATA_DIR/data/hermes"' "$PREFLIGHT"
  [ "$status" -eq 0 ]
}

# ---------------------------------------------------------------------------
# Behavioral (no root): mirrors preflight's §1b SOUL stanza minus the chowns,
# which need root + the foxinthebox user (same approach as the entrypoint
# #1045(B) suite). The control flow — fail-loud + seed-if-absent — is what these
# pin. Plain if/exit logic, so they run everywhere (no bash>=4 dependency).
# ---------------------------------------------------------------------------
_seed_soul() {
  local _fox_soul_src="$1"
  local _fox_soul_dest="$2"
  if [ "${FITB_DISABLE_AGENT_OVERLAY:-0}" != "1" ]; then
    if [ ! -f "$_fox_soul_src" ]; then
      echo "[preflight] ERROR: Fox SOUL.md missing at $_fox_soul_src — agent overlay enabled but install is broken." >&2
      exit 1
    fi
    if [ ! -f "$_fox_soul_dest" ]; then
      cp "$_fox_soul_src" "$_fox_soul_dest"
      echo "[preflight] seeded Fox SOUL.md -> $_fox_soul_dest"
    fi
  else
    echo "[preflight] skipping Fox SOUL seed (agent overlay disabled)"
  fi
}

@test "#1039 behavioral: missing SOUL src + overlay enabled aborts boot (exit 1)" {
  run bash -c 'set -euo pipefail; '"$(declare -f _seed_soul)"'; unset FITB_DISABLE_AGENT_OVERLAY; _seed_soul "/nonexistent/SOUL.md" "'"$BATS_TEST_TMPDIR"'/dest.md"'
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR: Fox SOUL.md missing"* ]]
}

@test "#1039 behavioral: FITB_DISABLE_AGENT_OVERLAY=1 is a no-op even with no SOUL src" {
  run bash -c 'set -euo pipefail; '"$(declare -f _seed_soul)"'; export FITB_DISABLE_AGENT_OVERLAY=1; _seed_soul "/nonexistent/SOUL.md" "'"$BATS_TEST_TMPDIR"'/dest.md"'
  [ "$status" -eq 0 ]
  [[ "$output" == *"skipping Fox SOUL seed"* ]]
}
