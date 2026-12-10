#!/usr/bin/env bash
# preflight.sh — Fox in the Box bare-metal pre-start script
#
# Called by ExecStartPre= in foxinthebox.service on every start.
# Replicates the first-run bootstrap, migration, and Tailscale Serve
# setup from packages/integration/entrypoint.sh — adapted for bare-metal
# (no /app or /data container paths; uses /opt/foxinthebox and ~/.foxinthebox).
#
# Idempotent — safe on every start.

set -euo pipefail

APP_DIR="/opt/foxinthebox"
HOME="${HOME:-/opt/foxinthebox}"
DATA_DIR="${FITB_DATA_DIR:-$HOME/.foxinthebox}"
DATA_VERSION_FILE="$DATA_DIR/version.txt"
APP_VERSION_FILE="$APP_DIR/version.txt"
ONBOARDING_FLAG="$DATA_DIR/config/onboarding.json"
DEFAULTS_DIR="$APP_DIR/defaults"
APPS_DIR="$DATA_DIR/apps"

_log() { echo "[preflight] $*"; }
_warn() { echo "[preflight] WARNING: $*" >&2; }

# ── 1. First-run or upgrade: bootstrap directory tree ─────────────────────────
mkdir -p \
    "$APPS_DIR" \
    "$DATA_DIR/config" \
    "$DATA_DIR/data/hermes" \
    "$DATA_DIR/data/mem0" \
    "$DATA_DIR/data/memos" \
    "$DATA_DIR/data/tailscale" \
    "$DATA_DIR/cache" \
    "$DATA_DIR/logs" \
    "$DATA_DIR/run" \
    "$DATA_DIR/state/webui"

# ── 1b. Fox persona (SOUL.md) seed + hermes-dir ownership — entrypoint parity ─
# The .deb boots via foxinthebox.service → preflight.sh → supervisord and NEVER
# through entrypoint.sh, so the container's SOUL seed (entrypoint.sh) does not
# run here. Port it: seed-if-absent into $HERMES_HOME ($DATA_DIR/data/hermes)
# before the gateway loads config. v0.23.6 _ensure_default_soul_md() seeds its
# in-code default but preserves a SOUL it doesn't recognize as a legacy
# template, so planting the Fox SOUL first makes it stick. Never clobbers a
# user-customized SOUL and is idempotent across restarts.
# FITB_DISABLE_AGENT_OVERLAY=1 boots vanilla Hermes (§19.4 additive & removable).
#
# Ownership first (unconditional, like the container entrypoint): preflight runs
# as root and mkdir'd $DATA_DIR/data/hermes at service start — AFTER postinst's
# `chown -R /opt/foxinthebox` — so it is root:root. The gateway runs as
# foxinthebox and must write there (mem0 state.json, the agent's atomic SOUL
# rewrite), so hand the tree to foxinthebox before (and regardless of) the seed.
chown -R foxinthebox:foxinthebox "$DATA_DIR/data/hermes"

if [ "${FITB_DISABLE_AGENT_OVERLAY:-0}" != "1" ]; then
    _fox_soul_src="$APP_DIR/fox-overlay/agent_overlay/SOUL.md"
    _fox_soul_dest="$DATA_DIR/data/hermes/SOUL.md"
    # Fail loud (§19.4 invariant 3): with the agent overlay enabled the Fox
    # SOUL.md MUST be present in the payload. A missing source is a broken
    # install, not a reason to silently seed nothing and serve a vanilla persona.
    if [ ! -f "$_fox_soul_src" ]; then
        echo "[preflight] ERROR: Fox SOUL.md missing at $_fox_soul_src — agent overlay enabled but install is broken." >&2
        exit 1
    fi
    if [ ! -f "$_fox_soul_dest" ]; then
        cp "$_fox_soul_src" "$_fox_soul_dest"
        chown foxinthebox:foxinthebox "$_fox_soul_dest"
        _log "seeded Fox SOUL.md -> $_fox_soul_dest"
    fi
else
    _log "skipping Fox SOUL seed (agent overlay disabled)"
fi

# ── 2. Seed default configs (cp -n = never overwrite user edits) ──────────────
if [ -d "$DEFAULTS_DIR" ]; then
    cp -n "$DEFAULTS_DIR"/* "$DATA_DIR/config/" 2>/dev/null || true
    # Default configs ship with Docker paths (/data/...) — rewrite for bare-metal.
    # Guard on the literal Docker path so this is a no-op on subsequent boots.
    if [ ! -f "/.within_container" ] && [ -f "$DATA_DIR/config/qdrant.yaml" ] \
       && grep -q "storage_path: /data/" "$DATA_DIR/config/qdrant.yaml"; then
        sed -i "s|: /data/|: ${DATA_DIR}/|g" "$DATA_DIR/config/qdrant.yaml"
    fi
fi

# ── 3. Write onboarding marker if missing ────────────────────────────────────
if [ ! -f "$ONBOARDING_FLAG" ]; then
    echo '{"completed": false}' > "$ONBOARDING_FLAG"
    _log "First run — onboarding marker created."
fi

# ── 4. App symlinks ───────────────────────────────────────────────────────────
_link_app() {
    local name="$1" src="$2" dest="$APPS_DIR/$name"
    if [ -L "$dest" ] && [ "$(readlink -f "$dest" 2>/dev/null || true)" = "$(readlink -f "$src" 2>/dev/null || true)" ]; then
        return 0
    fi
    [ -e "$dest" ] && rm -rf "$dest"
    ln -sfn "$src" "$dest"
    _log "Linked $name -> $src"
}
_link_app hermes-agent "$APP_DIR/hermes-agent"
_link_app hermes-webui "$APP_DIR/hermes-webui"

# ── 5. Version migration ──────────────────────────────────────────────────────
CURRENT_VERSION="0.0.0"
[ -f "$DATA_VERSION_FILE" ] && CURRENT_VERSION=$(cat "$DATA_VERSION_FILE")
LATEST_VERSION=$(cat "$APP_VERSION_FILE" 2>/dev/null || echo "0.0.0")

if [ "$CURRENT_VERSION" != "$LATEST_VERSION" ]; then
    _log "Version change: $CURRENT_VERSION -> $LATEST_VERSION"
    if [ -x "$APP_DIR/scripts/migrate.sh" ]; then
        "$APP_DIR/scripts/migrate.sh" "$CURRENT_VERSION" "$LATEST_VERSION"
    else
        _warn "migrate.sh not found — skipping migration."
    fi
    echo "$LATEST_VERSION" > "$DATA_VERSION_FILE"
fi

# ── 6. Workspace directory ────────────────────────────────────────────────────
WORKSPACE_DIR="${FITB_WORKSPACE_DIR:-$HOME/Fox in the Box}"
mkdir -p "$WORKSPACE_DIR"

# ── 7. Load hermes.env + patch hermes.yaml ────────────────────────────────────
HERMES_ENV="$DATA_DIR/config/hermes.env"
if [ -f "$HERMES_ENV" ]; then
    set -a
    # shellcheck source=/dev/null
    # Best-effort: hermes.env is user-writable. preflight runs as systemd
    # ExecStartPre= under set -e, so a malformed line here would abort preflight
    # and systemd would never reach ExecStart= — bricking desktop boot. Guard it
    # the same way as the container entrypoint; a missing key surfaces downstream
    # as "no provider configured", not as a failed start.
    source "$HERMES_ENV" || _warn "hermes.env failed to source (malformed) — continuing without it"
    set +a
fi

HERMES_YAML="$DATA_DIR/config/hermes.yaml"
if [ -f "$HERMES_YAML" ] && [ -n "${BRAVE_API_KEY:-}" ]; then
    # The placeholder lives inside a double-quoted YAML scalar
    # (BRAVE_API_KEY: "${BRAVE_API_KEY}"), so escape the value on two planes,
    # innermost first: YAML double-quoted rules (backslash then double-quote) so a
    # `"` in the key can't break the YAML, then sed replacement rules (backslash,
    # the `|` delimiter, the `&` back-reference) so the key is data, not a sed
    # program. Keep the sed non-fatal so no key content can brick boot under set -e.
    _brave_repl="${BRAVE_API_KEY}"
    _brave_repl="${_brave_repl//\\/\\\\}"   # YAML: backslash — must be first
    _brave_repl="${_brave_repl//\"/\\\"}"   # YAML: double-quote inside the scalar
    _brave_repl="${_brave_repl//\\/\\\\}"   # sed: backslash — must be first
    _brave_repl="${_brave_repl//|/\\|}"     # sed: delimiter
    _brave_repl="${_brave_repl//&/\\&}"     # sed: whole-match back-reference
    if ! sed -i "s|\${BRAVE_API_KEY}|${_brave_repl}|g" "$HERMES_YAML"; then
        _warn "could not patch BRAVE_API_KEY into hermes.yaml (web search disabled)"
    fi
fi

if [ -f "$HERMES_YAML" ] && ! grep -q "^skills:" "$HERMES_YAML"; then
    _log "Adding missing skills block to hermes.yaml..."
    cat >> "$HERMES_YAML" << EOF

# ── Skills ────────────────────────────────────────────────────────────────────
skills:
  external_dirs:
    - ${DATA_DIR}/apps/hermes-agent/skills
EOF
fi

# ── 8. supervisord.conf: BRAVE_API_KEY is no longer templated here ─────────────
# preflight runs as systemd ExecStartPre= — a separate process whose exports do
# not reach the ExecStart= supervisord, so the container's %(ENV_x)s recipe would
# hard-fail here. The gateway program runs via run-with-env.sh, which sources
# hermes.env (and ~/.hermes/.env) with `set -a`, so BRAVE_API_KEY reaches the
# gateway from its documented desktop source without any supervisord.conf sed.

# ── 9. Ensure RPC socket directory exists ────────────────────────────────────
# Service runs as root; create the supervisord RPC socket directory.
mkdir -p /run/foxinthebox
chmod 750 /run/foxinthebox

# ── 10. Tailscale Serve ──────────────────────────────────────────────────────
# Moved to foxinthebox-tailscale-serve.service (ExecStartPost= in the main
# unit). Running a background subshell in ExecStartPre= is unsafe — systemd
# may reap it when the pre-start phase completes.
# See: packages/deb/templates/foxinthebox-tailscale-serve.service.tmpl

_log "Preflight complete."
