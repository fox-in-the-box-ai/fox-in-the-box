#!/usr/bin/env bats
# tests/container/test_entrypoint_env.bats
# Run: bats tests/container/test_entrypoint_env.bats
#
# Regression gate for #907 — a corrupt/partial /data/config/hermes.env must not
# brick container boot. The entrypoint sources that user-writable file under
# `set -euo pipefail`; before the fix a single malformed line aborted PID 1
# before `exec supervisord`, so the container vanished under AutoRemove.

ENTRYPOINT="$BATS_TEST_DIRNAME/../../packages/integration/entrypoint.sh"
PREFLIGHT="$BATS_TEST_DIRNAME/../../packages/install-core/preflight.sh"

# ---------------------------------------------------------------------------
# Source-text gate: the guard must be present and no bare source may remain.
# This is the assertion that fails if the fix is ever reverted.
# ---------------------------------------------------------------------------
@test "#907: entrypoint sources hermes.env with a WARN-and-continue guard" {
  run grep -F 'source "$HERMES_ENV" || echo "[entrypoint] WARN:' "$ENTRYPOINT"
  [ "$status" -eq 0 ]
}

@test "#907: entrypoint has no bare 'source \"\$HERMES_ENV\"' on its own line" {
  # A bare source (optionally preceded by whitespace) with no '||' guard is the
  # bricking form. grep -E for a line that is only the source, no trailing '||'.
  run grep -nE '^[[:space:]]*source[[:space:]]+"\$HERMES_ENV"[[:space:]]*$' "$ENTRYPOINT"
  [ "$status" -ne 0 ]
}

@test "#907 desktop: preflight sources hermes.env with a WARN-and-continue guard" {
  # preflight runs as systemd ExecStartPre= under set -e; the same brick class.
  run grep -F 'source "$HERMES_ENV" || _warn' "$PREFLIGHT"
  [ "$status" -eq 0 ]
}

@test "#907 desktop: preflight has no bare 'source \"\$HERMES_ENV\"' on its own line" {
  run grep -nE '^[[:space:]]*source[[:space:]]+"\$HERMES_ENV"[[:space:]]*$' "$PREFLIGHT"
  [ "$status" -ne 0 ]
}

# ---------------------------------------------------------------------------
# Behavioral: the guard pattern under `set -euo pipefail` must survive a
# malformed file (both trigger classes) and still export a valid file's vars.
#
# The `source ... || echo WARN` guard suspends `set -e` for commands inside the
# sourced file only in bash >= 4 — the semantics the Debian-based container
# (bash 5.x) and CI (ubuntu, bash 5.x) actually run under. bash 3.2 (macOS
# /bin/bash) aborts regardless, so pin the behavioral cases to a modern bash and
# skip if none is present. The source-text gates above run everywhere.
# ---------------------------------------------------------------------------

# Echo the path to a bash >= 4, or nothing if none is found.
_modern_bash() {
  local b
  for b in bash /opt/homebrew/bin/bash /usr/local/bin/bash /bin/bash; do
    if command -v "$b" >/dev/null 2>&1 \
       && [ "$("$b" -c 'echo ${BASH_VERSINFO[0]}')" -ge 4 ] 2>/dev/null; then
      command -v "$b"
      return 0
    fi
  done
  return 1
}

# Mirrors the entrypoint's §5 load stanza exactly (guard form under set -a).
_load_env() {
  local HERMES_ENV="$1"
  set -a
  # shellcheck source=/dev/null
  source "$HERMES_ENV" || echo "[entrypoint] WARN: $HERMES_ENV failed to source (malformed) — continuing without it"
  set +a
}

@test "#907 Trigger A: unbalanced quote (syntax error) does not abort boot" {
  local bash5; bash5="$(_modern_bash)" || skip "no bash >= 4 here (macOS /bin/bash is 3.2); these run in CI (ubuntu, bash 5.x) and in the container (bash 5.x)"
  local env_file="$BATS_TEST_TMPDIR/hermes.env"
  printf 'OPENROUTER_API_KEY="unterminated\n' > "$env_file"
  run "$bash5" -c 'set -euo pipefail; '"$(declare -f _load_env)"'; _load_env "$1"; echo REACHED_HANDOFF' _ "$env_file"
  [ "$status" -eq 0 ]
  [[ "$output" == *"REACHED_HANDOFF"* ]]
  [[ "$output" == *"WARN:"* ]]
}

@test "#907 Trigger B: runtime-invalid line (value with a space) does not abort boot" {
  local bash5; bash5="$(_modern_bash)" || skip "no bash >= 4 here (macOS /bin/bash is 3.2); these run in CI (ubuntu, bash 5.x) and in the container (bash 5.x)"
  local env_file="$BATS_TEST_TMPDIR/hermes.env"
  # Syntactically valid (passes `bash -n`) but under `set -a` runs `router` as a
  # command → exit 127. This is why `bash -n` is not a sufficient guard.
  printf 'MODEL_PROVIDER=open router\n' > "$env_file"
  run "$bash5" -c 'set -euo pipefail; '"$(declare -f _load_env)"'; _load_env "$1"; echo REACHED_HANDOFF' _ "$env_file"
  [ "$status" -eq 0 ]
  [[ "$output" == *"REACHED_HANDOFF"* ]]
  [[ "$output" == *"WARN:"* ]]
}

@test "#907 happy path: a valid hermes.env still exports its vars" {
  local bash5; bash5="$(_modern_bash)" || skip "no bash >= 4 here (macOS /bin/bash is 3.2); these run in CI (ubuntu, bash 5.x) and in the container (bash 5.x)"
  local env_file="$BATS_TEST_TMPDIR/hermes.env"
  printf 'OPENROUTER_API_KEY=sk-valid-123\n' > "$env_file"
  run "$bash5" -c 'set -euo pipefail; '"$(declare -f _load_env)"'; _load_env "$1"; echo "KEY=$OPENROUTER_API_KEY"' _ "$env_file"
  [ "$status" -eq 0 ]
  [[ "$output" == *"KEY=sk-valid-123"* ]]
  [[ "$output" != *"WARN:"* ]]
}

# ---------------------------------------------------------------------------
# Boot-brick gate (v0.8.0 / CI round 1): supervisord moved from the dropped
# system `pip install supervisor` to the uv-built venv. The entrypoint must
# exec it from /app/hermes-agent/.venv/bin — the SAME venv install-core.sh
# installs supervisor into — or PID 1 dies before any program starts, invisible
# until the /health timeout. These are the regression seeds for that class.
# ---------------------------------------------------------------------------
INSTALL_CORE="$BATS_TEST_DIRNAME/../../packages/install-core/install-core.sh"

@test "v0.8.0 boot-brick: entrypoint execs supervisord from the uv venv" {
  run grep -F 'exec /app/hermes-agent/.venv/bin/supervisord' "$ENTRYPOINT"
  [ "$status" -eq 0 ]
}

@test "v0.8.0 boot-brick: entrypoint does NOT exec the stale /usr/local/bin/supervisord" {
  run grep -F 'exec /usr/local/bin/supervisord' "$ENTRYPOINT"
  [ "$status" -ne 0 ]
}

@test "v0.8.0 boot-brick: install-core installs supervisor into the venv the entrypoint execs" {
  # Robust to the Fox-layer --constraint list being wrapped across lines (the
  # lock constraint #1028 added a "${extra_constraint[@]}" arg, so this install
  # is no longer a single literal line): join line-continuations first, then
  # assert a `uv pip install ... supervisor` invocation that targets the agent
  # venv python. Regression seed is unchanged — supervisor must land in the SAME
  # uv venv the entrypoint execs supervisord from (--python "$agent_py"), never a
  # stale/system pip.
  local joined="$BATS_TEST_TMPDIR/install-core.joined"
  awk '{while(sub(/\\[[:space:]]*$/,"")){getline nxt; $0=$0" "nxt} print}' "$INSTALL_CORE" > "$joined"
  run grep -E 'uv pip install .*--python "\$agent_py".* supervisor( |$)' "$joined"
  [ "$status" -eq 0 ]
}

@test "v0.8.0 boot-brick: all three supervisord program PATHs point at the uv venv" {
  # A stale ${app}/venv/bin would resolve python/hermes to the base interpreter
  # with zero Fox deps → ModuleNotFound on first import of every program.
  run grep -Fc 'PATH="${venv_bin}:/usr/local/bin:/usr/bin:/bin"' "$INSTALL_CORE"
  [ "$status" -eq 0 ]
  [ "$output" -eq 3 ]
  run grep -F 'venv_bin="$app/hermes-agent/.venv/bin"' "$INSTALL_CORE"
  [ "$status" -eq 0 ]
}

# ---------------------------------------------------------------------------
# Memory-preflight boot-brick gate (#1048): the entrypoint runs the mem0_oss
# preflight at boot. Under the uv migration it MUST invoke the uv-venv
# interpreter (/app/hermes-agent/.venv/bin/python3) — a bare `python3` would
# resolve to the base interpreter with zero Fox deps, so the preflight import
# fails and memory silently never seeds its state.json. Same class as the
# supervisord-program gate above.
# ---------------------------------------------------------------------------

@test "#1048 preflight: entrypoint builds _preflight_cmd with the uv-venv python3" {
  # _preflight_cmd is `env`-continued across several lines (~285-287), so join
  # line-continuations first (same trick as the supervisor-install gate above),
  # then assert the preflight invocation resolves python from the uv venv.
  local joined="$BATS_TEST_TMPDIR/entrypoint.joined"
  awk '{while(sub(/\\[[:space:]]*$/,"")){getline nxt; $0=$0" "nxt} print}' "$ENTRYPOINT" > "$joined"
  run grep -F '/app/hermes-agent/.venv/bin/python3 -m plugins.memory.mem0_oss.preflight' "$joined"
  [ "$status" -eq 0 ]
}

@test "#1048 preflight: no bare 'python3 -m ...preflight' bypasses the uv venv" {
  # A whitespace-prefixed python/python3 (i.e. NOT the .venv/bin path, whose
  # python3 is slash-prefixed) is the boot-brick regression form.
  local joined="$BATS_TEST_TMPDIR/entrypoint.joined"
  awk '{while(sub(/\\[[:space:]]*$/,"")){getline nxt; $0=$0" "nxt} print}' "$ENTRYPOINT" > "$joined"
  run grep -nE '[[:space:]]python3? -m plugins\.memory\.mem0_oss\.preflight' "$joined"
  [ "$status" -ne 0 ]
}

# ---------------------------------------------------------------------------
# #1045(B): fail-loud Fox SOUL seed. With the agent overlay enabled the Fox
# SOUL.md MUST be baked into the image; a missing source is a broken build, not
# a reason to silently seed nothing and serve a vanilla persona. The seed stays
# seed-if-absent so a user-customized SOUL is never clobbered.
# ---------------------------------------------------------------------------

@test "#1045(B) source-text: entrypoint aborts when the SOUL source is missing (overlay enabled)" {
  run grep -F 'ERROR: Fox SOUL.md missing at $_fox_soul_src' "$ENTRYPOINT"
  [ "$status" -eq 0 ]
}

@test "#1045(B) source-text: SOUL seed stays seed-if-absent (never clobbers a user SOUL)" {
  run grep -F 'if [ ! -f "$_fox_soul_dest" ]; then' "$ENTRYPOINT"
  [ "$status" -eq 0 ]
}

# Mirrors the entrypoint's §4 SOUL-seed stanza (minus the chown, which needs
# root). Plain if/exit logic — no bash>=4 dependency, so it runs everywhere.
_seed_soul() {
  local _fox_soul_src="$1"
  local _fox_soul_dest="$2"
  if [ "${FITB_DISABLE_AGENT_OVERLAY:-0}" != "1" ]; then
    if [ ! -f "$_fox_soul_src" ]; then
      echo "[entrypoint] ERROR: Fox SOUL.md missing at $_fox_soul_src — agent overlay enabled but image build is broken." >&2
      exit 1
    fi
    if [ ! -f "$_fox_soul_dest" ]; then
      mkdir -p "$(dirname "$_fox_soul_dest")"
      cp "$_fox_soul_src" "$_fox_soul_dest"
      echo "[entrypoint] seeded Fox SOUL.md -> $_fox_soul_dest"
    fi
  else
    echo "[entrypoint] skipping Fox SOUL seed (agent overlay disabled)"
  fi
}

@test "#1045(B) behavioral: missing SOUL src + overlay enabled aborts boot (exit 1)" {
  run bash -c 'set -euo pipefail; '"$(declare -f _seed_soul)"'; unset FITB_DISABLE_AGENT_OVERLAY; _seed_soul "/nonexistent/SOUL.md" "'"$BATS_TEST_TMPDIR"'/dest.md"'
  [ "$status" -eq 1 ]
  [[ "$output" == *"ERROR: Fox SOUL.md missing"* ]]
}

@test "#1045(B) behavioral: FITB_DISABLE_AGENT_OVERLAY=1 is a no-op even with no SOUL src" {
  run bash -c 'set -euo pipefail; '"$(declare -f _seed_soul)"'; export FITB_DISABLE_AGENT_OVERLAY=1; _seed_soul "/nonexistent/SOUL.md" "'"$BATS_TEST_TMPDIR"'/dest.md"'
  [ "$status" -eq 0 ]
  [[ "$output" == *"skipping Fox SOUL seed"* ]]
}

@test "#1045(B) behavioral: present src + absent dest seeds the persona" {
  local src="$BATS_TEST_TMPDIR/src.md"
  local dest="$BATS_TEST_TMPDIR/dest.md"
  printf 'fox soul\n' > "$src"
  run bash -c 'set -euo pipefail; '"$(declare -f _seed_soul)"'; unset FITB_DISABLE_AGENT_OVERLAY; _seed_soul "'"$src"'" "'"$dest"'"'
  [ "$status" -eq 0 ]
  [ -f "$dest" ]
  [[ "$output" == *"seeded Fox SOUL.md"* ]]
}

@test "#1045(B) behavioral: existing (user) dest is never clobbered" {
  local src="$BATS_TEST_TMPDIR/src.md"
  local dest="$BATS_TEST_TMPDIR/dest.md"
  printf 'fox soul\n' > "$src"
  printf 'user soul\n' > "$dest"
  run bash -c 'set -euo pipefail; '"$(declare -f _seed_soul)"'; unset FITB_DISABLE_AGENT_OVERLAY; _seed_soul "'"$src"'" "'"$dest"'"'
  [ "$status" -eq 0 ]
  run cat "$dest"
  [ "$output" = "user soul" ]
}
