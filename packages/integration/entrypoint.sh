#!/usr/bin/env bash
# /app/entrypoint.sh — Fox in the Box container entrypoint
set -euo pipefail

# ── Constants ─────────────────────────────────────────────────────────────────
ONBOARDING_FLAG="/data/config/onboarding.json"
DEFAULTS_DIR="/app/defaults"
DATA_VERSION_FILE="/data/version.txt"
APP_VERSION_FILE="/app/version.txt"
APPS_DIR="/data/apps"
FITB_VERSION=$(cat "$APP_VERSION_FILE" 2>/dev/null || echo "v0.1.0")
FITB_DEV=${FITB_DEV:-0}  # 1 = bind mounts at /opt/fox-dev/* (see dev-init.sh)

# ── 1. First-run detection ─────────────────────────────────────────────────────
if [ ! -f "$ONBOARDING_FLAG" ]; then
    echo "[entrypoint] First run detected — bootstrapping /data ..."

    # Create full directory structure
    mkdir -p \
        /data/apps \
        /data/config \
        /data/data/hermes \
        /data/data/mem0 \
        /data/data/memos \
        /data/data/tailscale \
        /data/cache \
        /data/logs \
        /data/run \
        /data/state/webui

    # Seed default configs (only if the source directory exists)
    if [ -d "$DEFAULTS_DIR" ]; then
        cp -n "$DEFAULTS_DIR"/* /data/config/ 2>/dev/null || true
    fi

    # Write initial onboarding marker
    echo '{"completed": false}' > "$ONBOARDING_FLAG"

    echo "[entrypoint] Bootstrap complete."
else
    echo "[entrypoint] Existing /data detected — skipping first-run bootstrap."

    # Ensure any directories added in later versions are present
    mkdir -p \
        /data/apps \
        /data/config \
        /data/data/hermes \
        /data/data/mem0 \
        /data/data/memos \
        /data/data/tailscale \
        /data/cache \
        /data/logs \
        /data/run \
        /data/state/webui

    # Self-heal: if a previous install was partial, backfill any missing default configs.
    if [ -d "$DEFAULTS_DIR" ]; then
        cp -n "$DEFAULTS_DIR"/* /data/config/ 2>/dev/null || true
    fi
fi

# ── 2. Hermes app trees under /data/apps (supervisord paths) ───────────────────
# Production: repos are baked into the image at /app/hermes-* ; entrypoint places
# symlinks at /data/apps/hermes-* so the /data volume stays user state only.
# Dev (FITB_DEV=1): symlinks point at bind mounts under /opt/fox-dev/
_link_hermes_app() {
    local name="$1"
    local src="$2"
    local dest="$APPS_DIR/$name"

    mkdir -p "$APPS_DIR"
    if [ -L "$dest" ] && [ "$(readlink -f "$dest" 2>/dev/null || true)" = "$(readlink -f "$src" 2>/dev/null || true)" ]; then
        echo "[entrypoint] $name already linked -> $src"
        return 0
    fi
    if [ -e "$dest" ]; then
        echo "[entrypoint] Replacing $dest with symlink -> $src"
        rm -rf "$dest"
    fi
    ln -sfn "$src" "$dest"
    echo "[entrypoint] Linked $name -> $src"
}

if [ "$FITB_DEV" = "1" ]; then
    echo "[entrypoint] Dev mode — Hermes repos from bind mounts (/opt/fox-dev/)"
    # Ensure the dev-mount parent is world-traversable so the foxinthebox runtime
    # user (uid 999) can reach the bind-mounted trees. The mounts live OUT of
    # /root (0700, root-only) per #1068 — mirrors install-core.sh relocating the
    # uv-managed interpreter out of /root for the same reason. Docker auto-creates
    # the mount targets as root; this guarantees the parent's 0755 bits before
    # dev-init.sh probes readability as foxinthebox.
    mkdir -p /opt/fox-dev
    chmod 0755 /opt/fox-dev
    if [ -x "/app/scripts/dev-init.sh" ]; then
        /app/scripts/dev-init.sh
    else
        echo "[entrypoint] WARNING: /app/scripts/dev-init.sh not found"
    fi
    _link_hermes_app hermes-agent "/opt/fox-dev/hermes-agent"
    _link_hermes_app hermes-webui "/opt/fox-dev/hermes-webui"
    echo "[entrypoint] Installing Hermes packages from bind mounts (editable) ..."
    # Install the editable packages INTO the runtime venv, not the base
    # python 3.14 that a bare `pip` resolves to (/usr/local/bin/pip): the
    # gateway and webui import only from /app/hermes-agent/.venv, so an
    # editable install landing in the base interpreter is never read.
    # `--no-deps` is essential — the venv already carries the full frozen dep
    # set from the build-time `uv sync --frozen`, and a dep re-resolve under
    # pip would re-admit the py3.14 override pins uv cannot read (vulnerable
    # Pillow / pynacl) and abort the dev container under `set -euo pipefail`.
    # uv is on the runtime PATH (COPYd into the image); the uv-built venv
    # carries no pip of its own, so uv drives the install into it. Note: a
    # dependency newly added to a bind-mounted checkout is NOT picked up until
    # the image is rebuilt (--no-deps reuses the frozen set) — the accepted
    # tradeoff for a dev container that now boots instead of aborting.
    uv pip install --python /app/hermes-agent/.venv/bin/python3 -e "$APPS_DIR/hermes-agent" --no-deps --quiet
    if [ -f "$APPS_DIR/hermes-webui/pyproject.toml" ] || [ -f "$APPS_DIR/hermes-webui/setup.py" ]; then
        # hermes-webui takes its version dynamically via setuptools_scm, but the
        # bind-mounted submodule's .git is a `gitdir:` pointer to a path OUTSIDE
        # the mount (../../.git/modules/...), so there is no resolvable git repo
        # in-container: setuptools-scm raises LookupError and aborts the editable
        # build under `set -euo pipefail` (#1068). Pin a pretend version (the
        # versions.toml webui tag) for this one install so it skips the git read.
        # Scoped to this command and the dev path only; hermes-agent has a static
        # version and needs no pretend var, and prod (FITB_DEV=0) installs the
        # baked venv, not an editable mount.
        SETUPTOOLS_SCM_PRETEND_VERSION_FOR_HERMES_WEBUI="0.52.763" \
            uv pip install --python /app/hermes-agent/.venv/bin/python3 -e "$APPS_DIR/hermes-webui" --no-deps --quiet
    elif [ -f "$APPS_DIR/hermes-webui/requirements.txt" ]; then
        # Effectively dead today (hermes-webui ships a pyproject.toml, handled
        # above); kept as a fallback for a checkout that carries only a
        # requirements.txt.
        uv pip install --python /app/hermes-agent/.venv/bin/python3 -r "$APPS_DIR/hermes-webui/requirements.txt" --quiet
    else
        echo "[entrypoint] WARNING: hermes-webui has no pyproject.toml, setup.py, or requirements.txt — skipping install."
    fi

    # Mirror the baked overlay memory plugins into the dev agent tree (#1094).
    # install-core.sh::_install_memory_plugins() copies
    # packages/fox-overlay/agent_memory_plugins/*/ into the agent tree's
    # plugins/memory/ at IMAGE-BUILD time. The bind-mounted dev agent checkout
    # (/opt/fox-dev/hermes-agent) never received that build-time copy, so
    # `import plugins.memory.mem0_oss` fails and mem0 memory degrades. Replay
    # the same copy here, from the baked overlay at /app/fox-overlay, so the dev
    # tree matches a production image. plugins/memory/ is a regular package with
    # a single __path__, so a PYTHONPATH merge cannot substitute for the copy.
    # Runs as root (PID 1, pre-exec), ordering before mem0-migrate + gateway.
    if [ "${FITB_DISABLE_AGENT_OVERLAY:-0}" = "1" ]; then
        echo "[entrypoint] skipping dev memory-plugin overlay (agent overlay disabled)"
    else
        _mem_plugin_src="/app/fox-overlay/agent_memory_plugins"
        _mem_plugin_target="/opt/fox-dev/hermes-agent/plugins/memory"
        # Fail loud (§19.4 invariant 3): with the agent overlay enabled the baked
        # overlay plugins MUST exist in the image — a missing source is a broken
        # build, not a reason to silently ship a dev tree without mem0. A missing
        # target means the bind-mounted agent checkout dropped plugins/memory/.
        if [ ! -d "$_mem_plugin_src" ]; then
            echo "[entrypoint] ERROR: overlay memory plugins missing at $_mem_plugin_src — agent overlay enabled but image build is broken." >&2
            exit 1
        fi
        if [ ! -d "$_mem_plugin_target" ]; then
            echo "[entrypoint] ERROR: $_mem_plugin_target missing — bind-mounted hermes-agent has no plugins/memory/ (upstream layout changed?)." >&2
            exit 1
        fi
        for _plugin_src in "$_mem_plugin_src"/*/; do
            [ -d "$_plugin_src" ] || continue
            _plugin_name=$(basename "$_plugin_src")
            echo "[entrypoint] Installing dev memory plugin: $_plugin_name -> $_mem_plugin_target/"
            # cp -R (faithful to install-core); re-running overwrites the baked,
            # immutable plugin content cleanly on every container restart.
            cp -R "$_plugin_src" "$_mem_plugin_target/"
            # The cp ran as root, but the gateway reads this as foxinthebox
            # (uid 999) — chown the copy so it is readable (mirrors Dockerfile's
            # chown -R foxinthebox:foxinthebox of the baked agent tree).
            chown -R foxinthebox:foxinthebox "$_mem_plugin_target/$_plugin_name"
        done
    fi
else
    echo "[entrypoint] Hermes apps from container image (symlinks under $APPS_DIR)"
    if [ ! -d "/app/hermes-agent" ] || [ ! -d "/app/hermes-webui" ]; then
        echo "[entrypoint] ERROR: Baked Hermes trees missing under /app/ — image build is broken."
        exit 1
    fi
    _link_hermes_app hermes-agent "/app/hermes-agent"
    _link_hermes_app hermes-webui "/app/hermes-webui"
fi

# ── 3. Version migration ───────────────────────────────────────────────────────
CURRENT_VERSION="0.0.0"
if [ -f "$DATA_VERSION_FILE" ]; then
    CURRENT_VERSION=$(cat "$DATA_VERSION_FILE")
fi

LATEST_VERSION=$(cat "$APP_VERSION_FILE" 2>/dev/null || echo "0.0.0")

if [ "$CURRENT_VERSION" != "$LATEST_VERSION" ]; then
    echo "[entrypoint] Version change detected: $CURRENT_VERSION -> $LATEST_VERSION"
    if [ -x "/app/scripts/migrate.sh" ]; then
        /app/scripts/migrate.sh "$CURRENT_VERSION" "$LATEST_VERSION"
    else
        echo "[entrypoint] WARNING: /app/scripts/migrate.sh not found — skipping migration."
    fi
    echo "$LATEST_VERSION" > "$DATA_VERSION_FILE"
    echo "[entrypoint] Version file updated to $LATEST_VERSION."
else
    echo "[entrypoint] Version unchanged ($CURRENT_VERSION) — no migration needed."
fi

# ── 4. Fix permissions ─────────────────────────────────────────────────────────
# Exclude /data/data/tailscale — tailscaled runs as root and manages its own state.
# First, delete stale unix sockets from an ungracefully stopped previous
# run: macOS bind mounts (virtiofs) return ENOENT when chown touches a
# foreign socket, which aborts the fail-loud chown below — and with the
# desktop app's AutoRemove container, the resulting exit vanishes before
# anyone can read it ("Container disappeared", #817). Sockets are
# per-boot runtime artifacts and this entrypoint is PID 1, so every
# process that owned one is dead by definition — removal is always
# safe, whatever the socket is named and wherever it lives. The sweep
# therefore covers every tree the recursive chown walks, with no name
# filter; the chown itself stays fail-loud for everything real.
find /data/apps /data/config /data/data/hermes /data/data/mem0 \
    /data/data/memos /data/cache /data/logs /data/state \
    -type s -delete 2>/dev/null || true
echo "[entrypoint] Setting ownership on /data ..."
chown foxinthebox:foxinthebox /data
chown -R foxinthebox:foxinthebox \
    /data/apps \
    /data/config \
    /data/data/hermes \
    /data/data/mem0 \
    /data/data/memos \
    /data/cache \
    /data/logs \
    /data/state
# /data/run is kept root-owned (reserved for future use; supervisord pid/socket are
# under /run/fitb so bind-mounted /data from Docker Desktop does not break AF_UNIX).
# /data/data/tailscale is kept root-owned so tailscaled can write state.
chown root:root /data/run /data/data/tailscale

# Seed the Fox persona into $HERMES_HOME (/data/data/hermes) before the memory
# preflight / gateway load_config below. v0.23.6 _ensure_default_soul_md() seeds
# its in-code default but preserves any SOUL it doesn't recognize as a legacy
# template, so planting the Fox SOUL first makes it stick. Seed-if-absent never
# clobbers a user-customized SOUL and is idempotent across restarts.
# FITB_DISABLE_AGENT_OVERLAY=1 reproduces the retired _install_soul guard: a
# disabled-overlay build boots vanilla Hermes (§19.4 additive & removable).
if [ "${FITB_DISABLE_AGENT_OVERLAY:-0}" != "1" ]; then
    _fox_soul_src=/app/fox-overlay/agent_overlay/SOUL.md
    _fox_soul_dest=/data/data/hermes/SOUL.md
    # Fail loud (§19.4 invariant 3): with the agent overlay enabled the Fox
    # SOUL.md MUST be baked into the image. A missing source is a broken build,
    # not a reason to silently seed nothing and serve a vanilla persona.
    if [ ! -f "$_fox_soul_src" ]; then
        echo "[entrypoint] ERROR: Fox SOUL.md missing at $_fox_soul_src — agent overlay enabled but image build is broken." >&2
        exit 1
    fi
    if [ ! -f "$_fox_soul_dest" ]; then
        mkdir -p /data/data/hermes
        cp "$_fox_soul_src" "$_fox_soul_dest"
        chown foxinthebox:foxinthebox "$_fox_soul_dest"
        echo "[entrypoint] seeded Fox SOUL.md -> $_fox_soul_dest"
    fi
else
    echo "[entrypoint] skipping Fox SOUL seed (agent overlay disabled)"
fi

# v0.7.9 #145: /app/workspace is bind-mounted from the host (see
# packages/electron/src/docker-manager.js + packages/scripts/install.sh).
# Pre-fix, this path lived on the container's writable layer and was wiped
# on every container recreate — silent data loss for users whose chats
# asked the agent to write files. mkdir is no-op if the host mount already
# has files; chown ensures the foxinthebox user (which the agent runs as)
# can write here.
mkdir -p /app/workspace
chown -R foxinthebox:foxinthebox /app/workspace

# ── 5. Load environment ────────────────────────────────────────────────────────
HERMES_ENV="/data/config/hermes.env"
if [ -f "$HERMES_ENV" ]; then
    echo "[entrypoint] Loading environment from $HERMES_ENV ..."
    set -a
    # shellcheck source=/dev/null
    # Best-effort: hermes.env is user-writable (wizard/manual edits). A malformed
    # line must not brick boot — same contract as scripts/run-with-env.sh. A
    # missing/invalid key then surfaces downstream as "no provider configured"
    # via /readyz, not as a dead container.
    source "$HERMES_ENV" || echo "[entrypoint] WARN: $HERMES_ENV failed to source (malformed) — continuing without it"
    set +a
fi

# mem0's bundled PostHog telemetry is disabled at every Fox-managed process
# boundary. supervisord sets this per-program via environment=; the export
# here covers anything spawned from the entrypoint itself.
export MEM0_TELEMETRY=False

# ── 5a. Test-mode overrides (v0.7.7 #264) ──────────────────────────────────────
# When FITB_TEST_MODE=1 is set, Fox's webui_modules/test_hooks.py registers
# POST /test/* routes that let Playwright reset state between specs. Also
# pre-sets OPENROUTER_BASE_URL and OLLAMA_BASE_URL to mock-friendly defaults
# so tests can intercept those URLs via Playwright route handlers without
# needing to know what the test container's host networking looks like.
# NEVER set this in production: the /test/* routes bypass auth and mutate
# persisted state.
if [ "${FITB_TEST_MODE:-0}" = "1" ]; then
    echo "[entrypoint] FITB_TEST_MODE=1 — exporting test-mode defaults (do not use in production)"
    export OPENROUTER_BASE_URL="${OPENROUTER_BASE_URL:-http://127.0.0.1:9001/openrouter}"
    export OLLAMA_BASE_URL="${OLLAMA_BASE_URL:-http://127.0.0.1:9002/ollama}"
    # Memory is deterministic-off under test mode: Playwright specs assert the
    # explicit "disabled" state rather than racing provider resolution.
    export MEM0_OSS_DISABLED=1
fi

# ── 5b. Patch hermes.yaml with runtime env vars ────────────────────────────────
# Replace ${BRAVE_API_KEY} placeholder so Hermes MCP server gets the real key.
HERMES_YAML="/data/config/hermes.yaml"
if [ -f "$HERMES_YAML" ] && [ -n "${BRAVE_API_KEY:-}" ]; then
    # The placeholder lives inside a double-quoted YAML scalar
    # (BRAVE_API_KEY: "${BRAVE_API_KEY}"), so escape the value on two planes,
    # innermost first:
    #   1. YAML double-quoted rules — backslash then double-quote — so the value
    #      lands as a valid scalar (a `"` in the key can't break the YAML).
    #   2. sed replacement rules — backslash, the `|` delimiter, and the `&`
    #      whole-match back-reference — so the key is data, not a sed program.
    # The if/else keeps a pathological value (e.g. an embedded newline) from
    # bricking boot under set -e: escaping is the primary fix, the guard is the
    # residual safety net.
    _brave_repl="${BRAVE_API_KEY}"
    _brave_repl="${_brave_repl//\\/\\\\}"   # YAML: backslash — must be first
    _brave_repl="${_brave_repl//\"/\\\"}"   # YAML: double-quote inside the scalar
    _brave_repl="${_brave_repl//\\/\\\\}"   # sed: backslash — must be first
    _brave_repl="${_brave_repl//|/\\|}"     # sed: delimiter
    _brave_repl="${_brave_repl//&/\\&}"     # sed: whole-match back-reference
    if sed -i "s|\${BRAVE_API_KEY}|${_brave_repl}|g" "$HERMES_YAML"; then
        echo "[entrypoint] Patched BRAVE_API_KEY into $HERMES_YAML"
    else
        echo "[entrypoint] WARN: could not patch BRAVE_API_KEY into $HERMES_YAML (web search disabled)"
    fi
fi

# ── 5c. Ensure skills block is present in hermes.yaml ─────────────────────────
# Guard for existing installs that pre-date the skills config addition.
if [ -f "$HERMES_YAML" ] && ! grep -q "^skills:" "$HERMES_YAML"; then
    echo "[entrypoint] Adding missing skills.external_dirs to $HERMES_YAML ..."
    cat >> "$HERMES_YAML" << 'EOF'

# ── Skills ────────────────────────────────────────────────────────────────────
skills:
  external_dirs:
    - /data/apps/hermes-agent/skills
EOF
fi

# step 5d: memory preflight (added by resolution workstream)
# ── 5d. Memory preflight ──────────────────────────────────────────────────────
# Resolves the memory provider (no embed-server probe), seeds
# $HERMES_HOME/mem0_oss/state.json, and prints exactly one
# "memory: READY|OFF|ERROR — <reason>" line to the boot log (design §1.5).
# Warn-never-fail: memory problems must never block boot. Runs as
# foxinthebox — the preflight refuses uid 0, and the state file must be
# writable by the gateway user.
_preflight_cmd=(env HOME=/app HERMES_HOME=/data/data/hermes \
    PYTHONPATH=/data/apps/hermes-agent MEM0_TELEMETRY=False \
    /app/scripts/run-with-env.sh /app/hermes-agent/.venv/bin/python3 -m plugins.memory.mem0_oss.preflight)
if command -v runuser >/dev/null 2>&1; then
    runuser -u foxinthebox -- "${_preflight_cmd[@]}" \
        || echo "[entrypoint] WARN: memory preflight failed (non-fatal; memory state will be evaluated by the gateway)"
elif command -v setpriv >/dev/null 2>&1; then
    setpriv --reuid foxinthebox --regid foxinthebox --init-groups "${_preflight_cmd[@]}" \
        || echo "[entrypoint] WARN: memory preflight failed (non-fatal; memory state will be evaluated by the gateway)"
else
    echo "[entrypoint] WARN: neither runuser nor setpriv available — skipping memory preflight (gateway startup evaluation will seed state.json)"
fi

# ── 6. Tailscale Serve (background: after WebUI + Tailscale login) ─────────────
# Do not run `tailscale serve` before supervisord — nothing listens on :8787 yet.
# Wizard / install.sh complete Tailscale *after* first boot, so we must not require
# tailscaled.state at entrypoint start. Parent process execs supervisord below;
# this subshell survives, waits for /health, then polls until BackendState=Running.
#
# QA fix v0.4.7: ALSO grant the foxinthebox user permission to talk to
# tailscaled via `tailscale set --operator=foxinthebox`. Without this,
# the webui module (which runs as foxinthebox per supervisord.conf) gets
# "Access denied: checkprefs access denied" when calling `tailscale up`
# from /api/tailscale/up. tailscaled runs as root for NET_ADMIN; the
# operator-set is the supported way to delegate user-mode CLI access
# without giving up root daemon privileges. Issue surfaced during the
# v0.4.7 QA pass — the desktop Tailscale flow shipped in v0.4.4 was
# never actually working because of this.
(
    sleep 10
    _health_dead=240
    _hi=0
    while [ "$_hi" -lt "$_health_dead" ]; do
        if curl -fsS --connect-timeout 2 --max-time 6 "http://127.0.0.1:8787/health" >/dev/null 2>&1; then
            echo "[entrypoint] WebUI healthy — configuring Tailscale Serve after login (background)…"
            break
        fi
        _hi=$((_hi + 2))
        sleep 2
    done
    if [ "$_hi" -ge "$_health_dead" ]; then
        echo "[entrypoint] Tailscale Serve helper: WebUI /health not ready within ${_health_dead}s."
        exit 0
    fi
    # Wait briefly for tailscaled to be ready, then grant the webui user
    # operator access. Idempotent — tailscale stores this in its state
    # file so re-running is harmless. Best-effort: log + continue on error.
    _opi=0
    while [ "$_opi" -lt 60 ]; do
        if tailscale set --operator=foxinthebox 2>/dev/null; then
            echo "[entrypoint] Granted foxinthebox tailscale operator access."
            break
        fi
        _opi=$((_opi + 2))
        sleep 2
    done
    if [ "$_opi" -ge 60 ]; then
        echo "[entrypoint] WARNING: tailscale set --operator failed within 60s; webui /api/tailscale/up will fail until run by hand."
    fi
    # Up to ~15 min for user to finish Tailscale auth (wizard or manual).
    _ts_iters=450
    _ti=0
    while [ "$_ti" -lt "$_ts_iters" ]; do
        if tailscale status --json 2>/dev/null | python3 -c "
import json, sys
try:
    d = json.load(sys.stdin)
    sys.exit(0 if d.get('BackendState') == 'Running' else 1)
except Exception:
    sys.exit(1)
" 2>/dev/null; then
            # QA fix v0.4.7-WaveH: legacy positional-URL syntax
            # (`serve --bg / http://localhost:8787`) was removed in Tailscale
            # 1.60+. Modern form is `serve [--bg] <port>`. Verified during
            # v0.4.7 QA against tailscale 1.96.4. Older syntax silently
            # returned "invalid argument format" on every boot since the
            # tailscale binary in the image moved past that version.
            if tailscale serve --bg 8787 2>/dev/null; then
                echo "[entrypoint] Tailscale Serve configured (https → localhost:8787)."
            else
                echo "[entrypoint] WARNING: tailscale serve failed — may need HTTPS enabled at https://login.tailscale.com/admin/dns."
            fi
            exit 0
        fi
        _ti=$((_ti + 1))
        sleep 2
    done
    echo "[entrypoint] Tailscale Serve not configured (no Running backend within timeout — OK for port-only)."
) &

# ── 6b. Export BRAVE_API_KEY so the gateway inherits it from supervisord ───────
# The gateway receives the key by process-environment INHERITANCE, not via a
# supervisord environment= field: this entrypoint execs supervisord in the same
# process, supervisord passes its own environment to every child program, and a
# program's environment= line only ADDS/overrides keys. So exporting the value
# here (empty when unset) delivers it to the gateway for ANY content — a `"` or
# `,` would break supervisord's environment= grammar even via %(ENV_x)s (the
# value expands inside a double-quoted field), so it is intentionally kept out of
# environment= entirely. Inheritance never routes the value through a config
# grammar, so it is quote-safe by construction.
export BRAVE_API_KEY="${BRAVE_API_KEY:-}"

# ── 6c. Supervisord RPC socket directory (must not be on a host bind-mounted /data)
mkdir -p /run/fitb
chmod 755 /run/fitb

# ── 7. Hand off to supervisord ─────────────────────────────────────────────────
# supervisord lives in the uv-built venv (/app/hermes-agent/.venv/bin), NOT in
# /usr/local/bin — v0.8.0 dropped the system `pip install supervisor`; supervisor
# now rides the Fox-owned `uv pip install` into that venv (install-core.sh
# _pip_install_docker). Exec'ing the stale /usr/local/bin path would brick boot
# before any program starts. (supervisorctl is resolved by name via each
# program's venv-first PATH — see onboarding.py.)
echo "[entrypoint] Starting supervisord ..."
exec /app/hermes-agent/.venv/bin/supervisord -c /etc/supervisor/supervisord.conf
