#!/usr/bin/env bash
# /app/scripts/dev-init.sh — Dev mode validation (bind mounts from host)
# Only runs when FITB_DEV=1 is set during docker build
set -euo pipefail

echo "[dev-init] Dev mode — validating bind-mounted repos"

# Check that bind mounts are present. Mounted OUT of /root (0700, root-only) so
# the foxinthebox runtime user (uid 999) can traverse+read them — see #1068 and
# install-core.sh's identical relocation of the uv-managed interpreter.
HERMES_AGENT="/opt/fox-dev/hermes-agent"
HERMES_WEBUI="/opt/fox-dev/hermes-webui"

STATUS=0

# dev-init runs as root, so root can read any mount regardless of its mode. The
# gateway and webui run as foxinthebox (uid 999), so verify readability AS that
# user: a 0700 host checkout would pass a root-side test here and then crash-loop
# the services with "Permission denied" at boot (#1068). Fail loud instead.
# Mirrors the privilege drop the entrypoint uses for the memory preflight.
# Single-quoted on purpose: $1/$d must expand INSIDE the dropped-privilege
# `sh -c` below (where $1 is the mount dir), never in this parent shell.
# shellcheck disable=SC2016
_FOX_PROBE_SH='d="$1"; test -r "$d" || exit 1; test -x "$d" || exit 1; if [ -f "$d/pyproject.toml" ]; then cat "$d/pyproject.toml" >/dev/null 2>&1 || exit 1; fi; exit 0'
_readable_as_foxinthebox() {
    local dir="$1"
    if command -v runuser >/dev/null 2>&1; then
        runuser -u foxinthebox -- sh -c "$_FOX_PROBE_SH" _ "$dir"
    elif command -v setpriv >/dev/null 2>&1; then
        setpriv --reuid foxinthebox --regid foxinthebox --init-groups \
            sh -c "$_FOX_PROBE_SH" _ "$dir"
    else
        echo "[dev-init] WARNING: neither runuser nor setpriv available — skipping foxinthebox readability probe for $dir"
        return 0
    fi
}

# `-e`, not `-d`: a git submodule's `.git` is a FILE (a `gitdir:` pointer), and
# `pnpm dev:container` mounts the `forks/` submodules — so require `.git` to
# EXIST (file or dir), not to be a directory, or this gate false-fails a correct
# submodule mount and the container exits before the fix below ever runs (#1068).
if [ ! -e "$HERMES_AGENT/.git" ]; then
    echo "[dev-init] ✗ ERROR: $HERMES_AGENT/.git not found"
    echo "[dev-init]   Did you mount it? -v \$(pwd)/forks/hermes-agent:$HERMES_AGENT"
    STATUS=1
else
    echo "[dev-init] ✓ hermes-agent bound"
    AGENT_BRANCH=$(cd "$HERMES_AGENT" && git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "unknown")
    AGENT_COMMIT=$(cd "$HERMES_AGENT" && git rev-parse --short HEAD 2>/dev/null || echo "unknown")
    echo "[dev-init]   Branch: $AGENT_BRANCH, Commit: $AGENT_COMMIT"
    if ! _readable_as_foxinthebox "$HERMES_AGENT"; then
        echo "[dev-init] ✗ ERROR: $HERMES_AGENT is not readable/traversable by the runtime user (foxinthebox, uid 999)"
        echo "[dev-init]   The gateway runs as foxinthebox and would crash-loop on this mount (#1068)."
        echo "[dev-init]   Make the host checkout world-readable, e.g.: chmod -R a+rX forks/hermes-agent"
        STATUS=1
    fi
fi

# `-e` (see hermes-agent note above): submodule `.git` is a file, not a dir.
if [ ! -e "$HERMES_WEBUI/.git" ]; then
    echo "[dev-init] ✗ ERROR: $HERMES_WEBUI/.git not found"
    echo "[dev-init]   Did you mount it? -v \$(pwd)/forks/hermes-webui:$HERMES_WEBUI"
    STATUS=1
else
    echo "[dev-init] ✓ hermes-webui bound"
    WEBUI_BRANCH=$(cd "$HERMES_WEBUI" && git rev-parse --abbrev-ref HEAD 2>/dev/null || echo "unknown")
    WEBUI_COMMIT=$(cd "$HERMES_WEBUI" && git rev-parse --short HEAD 2>/dev/null || echo "unknown")
    echo "[dev-init]   Branch: $WEBUI_BRANCH, Commit: $WEBUI_COMMIT"
    if ! _readable_as_foxinthebox "$HERMES_WEBUI"; then
        echo "[dev-init] ✗ ERROR: $HERMES_WEBUI is not readable/traversable by the runtime user (foxinthebox, uid 999)"
        echo "[dev-init]   The webui runs as foxinthebox and would crash-loop on this mount (#1068)."
        echo "[dev-init]   Make the host checkout world-readable, e.g.: chmod -R a+rX forks/hermes-webui"
        STATUS=1
    fi
fi

if [ $STATUS -ne 0 ]; then
    echo "[dev-init] ERROR: Dev mode requires both repos to be bind-mounted. Exiting."
    exit 1
fi

echo "[dev-init] Dev initialization OK"
