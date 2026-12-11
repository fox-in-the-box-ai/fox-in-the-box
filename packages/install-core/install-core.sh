#!/usr/bin/env bash
# install-core.sh — Fox in the Box shared install logic
#
# Single source of truth for all install steps. Called by:
#   • packages/integration/Dockerfile  (FITB_CONTEXT=docker)
#   • packages/deb/control/postinst    (FITB_CONTEXT=bare-metal, default)
#
# Idempotent — safe to re-run on upgrade.
#
# Environment variables (all optional — sane defaults):
#   FITB_APP_DIR         App root. Default: /opt/foxinthebox  (bare-metal)
#                        Docker sets this to /app.
#   FITB_CONTEXT         docker | bare-metal (default: bare-metal)
#   FITB_VERSION         Written to version.txt. Default: read from $FITB_APP_DIR/version.txt.
#   FITB_SKIP_BINARIES   1 = skip qdrant + llama-server download. Default: 0.
#                        Docker sets 1 when binaries are already in a cached layer.
#   FITB_DISABLE_WEBUI_OVERLAY   1 = skip webui patch series. Default: 0.
#   FITB_DISABLE_AGENT_OVERLAY   1 = skip agent patch series + mem plugins + SOUL. Default: 0.
#   QDRANT_VERSION       Default: v1.9.4
#   LLAMACPP_VERSION     Default: b9026
#   FITB_OVERLAY_DIR     Path to fox-overlay package. Default: $FITB_APP_DIR/fox-overlay
#                        Docker passes /tmp/fox-overlay (COPYd before install-core runs).
#   FITB_PIP_CONSTRAINTS Path to a pip/uv constraints file. Default: unset (no constraints).
#                        Docker sets this to /app/requirements.lock: the committed lock
#                        is consumed as an additional --constraint on the non-frozen Fox
#                        layer (webui/overlay/supervisor + mem0ai/qdrant-client) so
#                        transitive deps (e.g. mem0's posthog) pin to the locked value
#                        for reproducible rebuilds. The agent cohort stays frozen via its
#                        own uv.lock (uv sync --frozen) and does not read this. The .deb
#                        postinst now sets it to /opt/foxinthebox/requirements.lock too,
#                        so bare-metal pins the same Fox layer the same way Docker does.

set -euo pipefail

# ── 0. Config ─────────────────────────────────────────────────────────────────
FITB_APP_DIR="${FITB_APP_DIR:-/opt/foxinthebox}"
FITB_CONTEXT="${FITB_CONTEXT:-bare-metal}"
if [ "$FITB_CONTEXT" = "docker" ]; then
    FITB_DATA_DIR="${FITB_DATA_DIR:-/data}"
else
    FITB_DATA_DIR="${FITB_DATA_DIR:-/opt/foxinthebox/.foxinthebox}"
fi
# Qdrant server pin. The standalone server and the pip-installed qdrant-client
# are intentionally independent: mem0 uses the client in embedded *path* mode
# (no server connection on any default path), and nothing on a default install
# path dials this server with a version-coupled client. Bump deliberately;
# never "latest".
QDRANT_VERSION="${QDRANT_VERSION:-v1.9.4}"
LLAMACPP_VERSION="${LLAMACPP_VERSION:-b9026}"
FITB_SKIP_BINARIES="${FITB_SKIP_BINARIES:-0}"
FITB_DISABLE_WEBUI_OVERLAY="${FITB_DISABLE_WEBUI_OVERLAY:-0}"
FITB_DISABLE_AGENT_OVERLAY="${FITB_DISABLE_AGENT_OVERLAY:-0}"
FITB_OVERLAY_DIR="${FITB_OVERLAY_DIR:-$FITB_APP_DIR/fox-overlay}"

FITB_VERSION="${FITB_VERSION:-$(cat "$FITB_APP_DIR/version.txt" 2>/dev/null || echo "unknown")}"

# Arch detection — works on host (uname -m) and inside Docker (TARGETARCH set externally)
case "${TARGETARCH:-$(uname -m)}" in
    aarch64|arm64) ARCH_QDRANT="aarch64"; ARCH_LLAMA="arm64" ;;
    *)             ARCH_QDRANT="x86_64";  ARCH_LLAMA="x64"   ;;
esac

_log()  { echo "[install-core] $*"; }
_warn() { echo "[install-core] WARNING: $*" >&2; }
_die()  { echo "[install-core] ERROR: $*" >&2; exit 1; }

_log "Starting Fox in the Box install (version=$FITB_VERSION, context=$FITB_CONTEXT, app=$FITB_APP_DIR)"

# ── 0b. Embedding-model pin (embed-model.lock) ────────────────────────────────
# Single source of truth for the embed model URL / sha256 / filename. The lock
# always lives beside this script: deb → $APPDIR (build.sh stages both files
# there), docker → /tmp (the Dockerfile COPYs it next to install-core.sh).
# Sourced OUTSIDE the FITB_SKIP_BINARIES gate on purpose: the Docker image
# build runs with FITB_SKIP_BINARIES=1 yet still writes the supervisord
# heredoc, which needs EMBED_MODEL_FILENAME for the embed-server command.
EMBED_MODEL_LOCK="$(dirname "$0")/embed-model.lock"
if [ -f "$EMBED_MODEL_LOCK" ]; then
    # shellcheck source=/dev/null
    . "$EMBED_MODEL_LOCK"
else
    _warn "embed-model.lock not found at $EMBED_MODEL_LOCK — embed-server will not be configured"
fi
EMBED_MODEL_URL="${EMBED_MODEL_URL:-}"
EMBED_MODEL_SHA256="${EMBED_MODEL_SHA256:-}"
EMBED_MODEL_FILENAME="${EMBED_MODEL_FILENAME:-}"

# ── 1. Qdrant binary ──────────────────────────────────────────────────────────
_install_qdrant() {
    local dest="$FITB_APP_DIR/qdrant/qdrant"
    if [ -x "$dest" ]; then
        _log "qdrant already present — skipping download"
        return 0
    fi
    _log "Downloading qdrant $QDRANT_VERSION ($ARCH_QDRANT)..."
    mkdir -p "$FITB_APP_DIR/qdrant"
    local ver="$QDRANT_VERSION"
    if [ "$ver" = "latest" ]; then
        ver=$(curl -fsSL -o /dev/null -w '%{url_effective}' \
            https://github.com/qdrant/qdrant/releases/latest \
            | sed 's|.*/tag/||')
    fi
    curl -fsSL \
        "https://github.com/qdrant/qdrant/releases/download/${ver}/qdrant-${ARCH_QDRANT}-unknown-linux-musl.tar.gz" \
        | tar -xzf - -C "$FITB_APP_DIR/qdrant"
    chmod +x "$dest"
    _log "qdrant installed at $dest"
}

# ── 2. llama-server binary ────────────────────────────────────────────────────
_install_llama_server() {
    local dest="$FITB_APP_DIR/llama-cpp/llama-server"
    if [ -x "$dest" ]; then
        _log "llama-server already present — skipping download"
        return 0
    fi
    _log "Downloading llama-server $LLAMACPP_VERSION ($ARCH_LLAMA)..."
    mkdir -p "$FITB_APP_DIR/llama-cpp"
    curl -fsSL \
        "https://github.com/ggml-org/llama.cpp/releases/download/${LLAMACPP_VERSION}/llama-${LLAMACPP_VERSION}-bin-ubuntu-${ARCH_LLAMA}.tar.gz" \
        | tar -xzf - -C "$FITB_APP_DIR/llama-cpp" --strip-components=1
    chmod +x "$dest"
    _log "llama-server installed at $dest"
}

# ── 2b. Embedding model (mem0 local embedder — pin in embed-model.lock) ───────
# Stronger than the _install_llama_server existence-only skip: the skip here
# requires a matching sha256, so a corrupt or superseded model is re-fetched.
# Failures warn and continue — never fail the dpkg transaction under set -e;
# a missing/corrupt model surfaces as a visible memory error at runtime, and
# every subsequent postinst re-run retries the download.
_install_embed_model() {
    if [ -z "$EMBED_MODEL_URL" ] || [ -z "$EMBED_MODEL_SHA256" ] || [ -z "$EMBED_MODEL_FILENAME" ]; then
        _warn "embed-model.lock keys missing — skipping embedding model install"
        return 0
    fi
    local dest="$FITB_APP_DIR/models/$EMBED_MODEL_FILENAME"
    if [ -f "$dest" ] && echo "$EMBED_MODEL_SHA256  $dest" | sha256sum -c --status 2>/dev/null; then
        _log "embedding model already present and verified — skipping download"
        return 0
    fi
    _log "Downloading embedding model $EMBED_MODEL_FILENAME..."
    mkdir -p "$FITB_APP_DIR/models"
    if ! curl -fsSL "$EMBED_MODEL_URL" -o "$dest"; then
        _warn "embedding model download failed — memory will report an error until a later install run succeeds"
        rm -f "$dest"
        return 0
    fi
    if ! echo "$EMBED_MODEL_SHA256  $dest" | sha256sum -c --status 2>/dev/null; then
        _warn "embedding model sha256 mismatch — removing; memory will report an error until a later install run succeeds"
        rm -f "$dest"
        return 0
    fi
    _log "embedding model installed at $dest"
}

# ── 3. Hermes repos — clone or sync to pinned upstream tags ───────────────────
# Reads tags from packages/fox-overlay/versions.toml (relative to FITB_OVERLAY_DIR).
_read_versions_toml() {
    local toml="$FITB_OVERLAY_DIR/versions.toml"
    [ -f "$toml" ] || _die "versions.toml not found at $toml"
    WEBUI_TAG=$(grep 'hermes_webui_tag' "$toml" | sed 's/.*= *"\(.*\)"/\1/')
    WEBUI_URL=$(grep 'hermes_webui_url' "$toml" | sed 's/.*= *"\(.*\)"/\1/')
    AGENT_TAG=$(grep 'hermes_agent_tag' "$toml" | sed 's/.*= *"\(.*\)"/\1/')
    AGENT_URL=$(grep 'hermes_agent_url' "$toml" | sed 's/.*= *"\(.*\)"/\1/')
    [ -n "$WEBUI_TAG" ] && [ -n "$AGENT_TAG" ] || _die "Failed to parse tags from $toml"
    _log "Pinned: hermes-webui=$WEBUI_TAG  hermes-agent=$AGENT_TAG"
}

_sync_repo() {
    local name="$1" url="$2" tag="$3"
    local dest="$FITB_APP_DIR/$name"
    if [ -d "$dest/.git" ]; then
        _log "$name exists — fetching tag $tag..."
        git -C "$dest" fetch --depth=1 origin "refs/tags/$tag:refs/tags/$tag" 2>/dev/null || \
            git -C "$dest" fetch --depth=1 origin "$tag"
        git -C "$dest" checkout "$tag" --quiet
        # Make the tree pristine at the pinned tag before the patch series
        # applies. On the persistent self-hosted runner a prior build can leave
        # modified tracked files or untracked new-file-patch leftovers in this
        # checkout, which make `git apply` fail or land patches onto dirty
        # state. $dest is the build-time checkout of the Hermes repo, which
        # persists across builds on the self-hosted runner (hence the leftovers),
        # so resetting and cleaning it is safe and intended. (#919)
        git -C "$dest" reset --hard "$tag" --quiet
        git -C "$dest" clean -fdx --quiet
    else
        _log "Cloning $name @ $tag..."
        rm -rf "$dest"
        git clone --depth=1 --branch "$tag" "$url" "$dest" --quiet
    fi
    # Remove .git gitlink file left by a COPY'd submodule (Docker path).
    # .git in a submodule COPY is a plain file (the gitlink), not a directory.
    # Deleting it is safe — nothing inside the container reads it, and
    # git apply requires it to be absent to avoid choke on broken pointer.
    [ -f "$dest/.git" ] && rm -f "$dest/.git" || true
}

_sync_hermes_repos() {
    # In Docker context, the repos are already COPYd by the Dockerfile at the
    # correct pinned tag. We only need to remove the gitlink and we're done.
    if [ "$FITB_CONTEXT" = "docker" ]; then
        _log "Docker context — repos already COPYd; cleaning gitlinks only"
        [ -f "$FITB_APP_DIR/hermes-agent/.git" ] && rm -f "$FITB_APP_DIR/hermes-agent/.git" || true
        [ -f "$FITB_APP_DIR/hermes-webui/.git" ] && rm -f "$FITB_APP_DIR/hermes-webui/.git" || true
        return 0
    fi
    _read_versions_toml
    _sync_repo hermes-agent "$AGENT_URL" "$AGENT_TAG"
    _sync_repo hermes-webui "$WEBUI_URL" "$WEBUI_TAG"
}

# ── 4. Apply fox-overlay patch series ────────────────────────────────────────
_apply_patch_series() {
    local target="$1"        # e.g. $FITB_APP_DIR/hermes-webui
    local patch_dir="$2"     # e.g. $FITB_OVERLAY_DIR/patches/webui
    local label="$3"         # e.g. "webui"

    local series_file="$patch_dir/series"
    [ -f "$series_file" ] || { _log "$label: no series file — skipping"; return 0; }

    local patches
    patches=$(tr -d '\r' < "$series_file" | grep -vE '^\s*$|^\s*#' || true)
    if [ -z "$patches" ]; then
        _log "$label: series file empty — skipping"
        return 0
    fi

    _log "Applying $label patch series in $target..."
    # Ensure we're in a git-apply-able state (no broken gitlink)
    [ -f "$target/.git" ] && rm -f "$target/.git" || true

    echo "$patches" | while IFS= read -r p; do
        [ -z "$p" ] && continue
        local patch_file="$patch_dir/$p"
        [ -f "$patch_file" ] || _die "Patch file missing: $patch_file"
        _log "  checking $label/$p"
        if ! err=$(git -C "$target" apply --check "$patch_file" 2>&1); then
            echo "::error::patch $label/$p failed --check"
            echo "----- git apply --check output -----"
            echo "$err"
            echo "------------------------------------"
            _die "Patch check failed — aborting"
        fi
        git -C "$target" apply "$patch_file"
        _log "  applied $label/$p"
    done
    _log "$label patch series applied."
}

_apply_patches() {
    if [ "$FITB_DISABLE_WEBUI_OVERLAY" = "1" ]; then
        _log "FITB_DISABLE_WEBUI_OVERLAY=1 — skipping webui patches"
    else
        _apply_patch_series \
            "$FITB_APP_DIR/hermes-webui" \
            "$FITB_OVERLAY_DIR/patches/webui" \
            "webui"
    fi

    if [ "$FITB_DISABLE_AGENT_OVERLAY" = "1" ]; then
        _log "FITB_DISABLE_AGENT_OVERLAY=1 — skipping agent patches"
    else
        _apply_patch_series \
            "$FITB_APP_DIR/hermes-agent" \
            "$FITB_OVERLAY_DIR/patches/agent" \
            "agent"
    fi
}

# ── 5. WebUI brand assets + browser titles ────────────────────────────────────
_install_webui_branding() {
    [ "$FITB_DISABLE_WEBUI_OVERLAY" = "1" ] && { _log "Skipping WebUI branding (overlay disabled)"; return 0; }
    local installer="$FITB_OVERLAY_DIR/install_webui_branding.py"
    local target="$FITB_APP_DIR/hermes-webui"

    [ -f "$installer" ] || _die "WebUI branding installer missing at $installer"
    [ -d "$target/static" ] || _die "hermes-webui/static missing — upstream layout changed?"
    python3 "$installer" "$target" --overlay-root "$FITB_OVERLAY_DIR"
    _log "Installed Fox WebUI icons and browser-title branding → $target"
}

# ── 6. Agent memory plugins ───────────────────────────────────────────────────
_install_memory_plugins() {
    [ "$FITB_DISABLE_AGENT_OVERLAY" = "1" ] && { _log "Skipping memory plugins (overlay disabled)"; return 0; }
    local src="$FITB_OVERLAY_DIR/agent_memory_plugins"
    local target="$FITB_APP_DIR/hermes-agent/plugins/memory"

    [ -d "$src" ] || { _log "No agent_memory_plugins directory — skipping"; return 0; }
    [ -d "$target" ] || _die "hermes-agent missing plugins/memory/ — upstream layout changed?"

    for plugin_src in "$src"/*/; do
        [ -d "$plugin_src" ] || continue
        local name; name=$(basename "$plugin_src")
        _log "Installing memory plugin: $name"
        cp -R "$plugin_src" "$target/"
    done
}

# ── 7. .fox-removals ─────────────────────────────────────────────────────────
_apply_removals() {
    [ "$FITB_DISABLE_WEBUI_OVERLAY" = "1" ] && { _log "Skipping removals (overlay disabled)"; return 0; }
    local manifest="$FITB_OVERLAY_DIR/.fox-removals"
    [ -f "$manifest" ] || { _log "No .fox-removals manifest — skipping"; return 0; }

    local removals
    removals=$(tr -d '\r' < "$manifest" | grep -vE '^\s*$|^\s*#' || true)
    [ -z "$removals" ] && { _log ".fox-removals empty — skipping"; return 0; }

    _log "Applying .fox-removals..."
    local target="$FITB_APP_DIR/hermes-webui"
    echo "$removals" | while IFS= read -r p; do
        [ -z "$p" ] && continue
        if [ -e "$target/$p" ]; then
            _log "  rm $p"
            rm -f -- "$target/$p"
        else
            _log "  (absent — no-op) $p"
        fi
    done
}

# ── 9. Python install ─────────────────────────────────────────────────────────
# Both contexts install with uv (bare-metal converged onto uv in #1039). uv is
# MANDATORY, not a preference: the agent at v0.23.6 pins core deps behind
# [tool.uv] override-dependencies (Pillow 13.0.0, cryptography 50.0.2,
# pynacl>=1.6) that pip cannot read — a pip install silently re-admits
# vulnerable Pillow 12.3.0 + pynacl 1.5.0. Both run `uv sync --frozen` on the
# agent's OWN uv.lock + a Fox-owned `uv pip install` for the webui/overlay/
# supervisor and mem0ai/qdrant-client cohort. The two paths differ ONLY in:
#   • venv location — docker /app/hermes-agent/.venv vs bare-metal $app/venv
#     (bare-metal keeps $app/venv so the systemd unit, _write_supervisord_conf,
#     and the bats suites don't move);
#   • interpreter source — docker binds the base image's python:3.14-slim;
#     bare-metal has no python3.14 apt package, so uv provisions a managed
#     CPython 3.14 (the uv binary ships in the .deb payload at $app/bin/uv).
# A future edit touching one branch MUST consciously touch the other.
_pip_install() {
    if [ "$FITB_CONTEXT" = "docker" ]; then
        _pip_install_docker
    else
        _pip_install_bare_metal
    fi
}

# Docker: uv-built venv at /app/hermes-agent/.venv.
_pip_install_docker() {
    local app="$FITB_APP_DIR"
    local venv="$app/hermes-agent/.venv"
    local agent_py="$venv/bin/python"

    command -v uv >/dev/null 2>&1 || _die "uv not found in docker context — it is required to honour the agent's [tool.uv] override-dependencies (pip cannot read them and would re-admit vulnerable Pillow/pynacl). Bake uv into the image before install-core runs."

    # 1) Agent closure from ITS OWN lock. --frozen ALWAYS (the lock's
    # exclude-newer is relative; any resolving op would float pins by build
    # date). The base image's python3.14 is used explicitly so uv never downloads
    # a managed interpreter. uv auto-applies the lock's override-dependencies; a
    # later `uv pip check` reports the Pillow 13 / cryptography 50 override
    # mismatch vs browser-harness/alibabacloud — that is EXPECTED, not a failure.
    _log "Installing hermes-agent[anthropic,bedrock,google] via uv sync --frozen..."
    uv sync --frozen --no-dev \
        --python /usr/local/bin/python3 \
        --project "$app/hermes-agent" \
        --extra anthropic --extra bedrock --extra google

    # Freeze the agent cohort right after sync and CONSTRAIN every subsequent
    # (non-frozen) install against it, so adding webui/overlay/supervisor/memory
    # can never DOWNGRADE a pin the agent lock chose (e.g. numpy/pydantic_core):
    # a conflicting requirement now fails the build loudly instead of silently
    # mutating the agent closure out from under the lock. New (memory/webui-only)
    # packages are unaffected — a constraint caps versions, it never requires.
    local agent_constraint="/tmp/fitb-agent-venv.constraint"
    uv pip freeze --python "$agent_py" --exclude-editable > "$agent_constraint"

    # Also pin the non-frozen Fox layer against the committed lock
    # (FITB_PIP_CONSTRAINTS → /app/requirements.lock in docker). The agent freeze
    # above does NOT include mem0's transitive deps (e.g. posthog), so without this
    # they float to latest-compatible at build time and drift the baked venv off
    # requirements.lock. uv accepts repeated --constraint flags, so this stacks on
    # the agent freeze. Guarded on set+exists so bare-metal (var unset) is a no-op;
    # the `uv sync --frozen` call above is intentionally left unconstrained.
    local extra_constraint=()
    if [ -n "${FITB_PIP_CONSTRAINTS:-}" ] && [ -f "$FITB_PIP_CONSTRAINTS" ]; then
        extra_constraint=(--constraint "$FITB_PIP_CONSTRAINTS")
        _log "Pinning Fox layer against committed lock: $FITB_PIP_CONSTRAINTS"
    fi

    # 2) Fox-owned additions into the SAME venv (installed with uv pip install so
    # there is no resolver drift away from the agent lock's pins).
    _log "Installing hermes-webui into the agent venv..."
    if [ -f "$app/hermes-webui/requirements.txt" ]; then
        uv pip install --python "$agent_py" --constraint "$agent_constraint" \
            "${extra_constraint[@]}" \
            -r "$app/hermes-webui/requirements.txt"
    elif [ -f "$app/hermes-webui/setup.py" ] || \
         grep -q '^\[build-system\]' "$app/hermes-webui/pyproject.toml" 2>/dev/null; then
        uv pip install --python "$agent_py" --constraint "$agent_constraint" \
            "${extra_constraint[@]}" \
            -e "$app/hermes-webui"
    else
        _die "hermes-webui has no requirements.txt, setup.py, or installable pyproject.toml"
    fi

    _log "Installing fox-overlay into the agent venv..."
    uv pip install --python "$agent_py" --constraint "$agent_constraint" \
        "${extra_constraint[@]}" \
        -e "$FITB_OVERLAY_DIR"

    _log "Installing supervisor into the agent venv..."
    uv pip install --python "$agent_py" --constraint "$agent_constraint" \
        "${extra_constraint[@]}" supervisor

    # 3) Memory cohort — re-owned as first-class Fox pins because upstream DELETED
    # the agent [mem0] extra (a0d425d60f). mem0ai 2.0.18 closes
    # GHSA-5324-3w58-qpp2 (cross-tenant memory leak); it + qdrant-client carry
    # only lower-bound constraints that the agent cohort already satisfies, so
    # this stays wheels-only (both are pure py3-none-any wheels). The
    # qdrant-client PIP pin (1.19.0) is deliberately independent of the standalone
    # Qdrant SERVER binary (QDRANT_VERSION).
    _log "Installing memory cohort (mem0ai + qdrant-client) into the agent venv..."
    uv pip install --python "$agent_py" --constraint "$agent_constraint" \
        "${extra_constraint[@]}" \
        mem0ai==2.0.18 qdrant-client==1.19.0
}

# Bare-metal / .deb: uv-provisioned venv at $FITB_APP_DIR/venv (NOT the
# container's hermes-agent/.venv — bare-metal keeps the venv where the systemd
# unit, _write_supervisord_conf, and the bats suites already expect it). Mirrors
# _pip_install_docker: the agent cohort from its own frozen uv.lock, then the
# Fox-owned webui/overlay/supervisor + mem0ai/qdrant-client layer constrained
# against the agent freeze. uv owns the Python 3.14 interpreter (#1039).
_pip_install_bare_metal() {
    local app="$FITB_APP_DIR"
    local venv="$app/venv"
    local agent_py="$venv/bin/python"

    # Prefer the uv binary bundled in the .deb payload (packages/deb/build.sh
    # stages it at $app/bin/uv); fall back to one on PATH for non-.deb callers.
    local uv_bin="$app/bin/uv"
    [ -x "$uv_bin" ] || uv_bin="$(command -v uv || true)"

    # I-3 (#1039): fail loud instead of letting uv emit an opaque resolver error.
    [ -n "$uv_bin" ] && [ -x "$uv_bin" ] || _die "uv not found (looked for $app/bin/uv and \$PATH). The bare-metal install provisions the venv with uv now (Python 3.14 migration, #1039); reinstall the .deb so the bundled uv is present, or install uv on PATH."

    # Resolve the interpreter uv will bind. hermes-agent v0.23.6 gates on
    # Python >= 3.14 (#1039). If no 3.14 is installed AND uv-managed downloads
    # are disabled, `uv sync` would fail with an unreadable ResolutionImpossible —
    # turn that into a legible, ticketed error here.
    local found_py=""
    if found_py="$("$uv_bin" python find 3.14 2>/dev/null)" && [ -n "$found_py" ]; then
        _log "uv will bind Python 3.14 interpreter: $found_py"
    else
        # Normalise the operator-supplied value (trim + lowercase) before the
        # match; uv treats never|manual (and the 0|false boolean forms) as
        # "do not auto-download".
        local uv_downloads
        uv_downloads="$(printf '%s' "${UV_PYTHON_DOWNLOADS:-automatic}" | tr '[:upper:]' '[:lower:]' | tr -d '[:space:]')"
        case "$uv_downloads" in
            never|manual|0|false)
                _die "no Python 3.14 interpreter is available and uv-managed downloads are disabled (UV_PYTHON_DOWNLOADS=${UV_PYTHON_DOWNLOADS:-}). hermes-agent v0.23.6 requires Python >= 3.14 (#1039). Allow uv to manage interpreters (unset UV_PYTHON_DOWNLOADS or set it to 'automatic'), or install Python 3.14, then re-run."
                ;;
            *)
                _log "no system Python 3.14 found — uv will fetch a managed CPython 3.14 (#1039)"
                ;;
        esac
    fi

    # Bare-metal analogues of the docker path's build env:
    #   UV_PROJECT_ENVIRONMENT → build the venv at $app/venv, not uv's default
    #     .venv beside the project, so the systemd unit / supervisord.conf path
    #     stays put.
    #   UV_PYTHON_INSTALL_DIR  → keep the uv-managed CPython INSIDE the app tree.
    #     postinst runs as root; uv's default install dir is root's XDG data home
    #     (/root/.local/share/uv/python), which the foxinthebox runtime user
    #     cannot traverse (/root is 0700) — the venv's bin/python would symlink
    #     into /root and every supervisord program (user=foxinthebox) would be
    #     denied exec on first boot. $app/python is covered by postinst's
    #     `chown -R foxinthebox:foxinthebox /opt/foxinthebox`, which runs AFTER
    #     install-core (the same chain that already owns $app/venv).
    #   UV_NO_CACHE=1          → the pip path's --no-cache-dir (a .deb postinst
    #     has no persistent uv cache worth keeping).
    #   UV_COMPILE_BYTECODE=1  → precompile .pyc into the venv for first-boot
    #     parity with Wave 2B (keeps cold boot off the 45s/90s startup gate).
    export UV_PROJECT_ENVIRONMENT="$venv"
    export UV_PYTHON_INSTALL_DIR="$app/python"
    export UV_NO_CACHE=1
    export UV_COMPILE_BYTECODE=1

    # Upgrade from a pre-#1039 .deb left a python3.11 pip venv at $venv. uv would
    # otherwise have to recreate it on the interpreter mismatch; do it explicitly
    # so the new venv binds the managed 3.14 under $app/python and never reuses a
    # stale 3.11 (or a bin/python symlinked into the old interpreter). Fresh
    # installs (no $venv) and idempotent re-runs (already 3.14) skip the removal.
    if [ -d "$venv" ]; then
        if [ -x "$venv/bin/python" ] && \
           "$venv/bin/python" -c 'import sys; sys.exit(0 if sys.version_info[:2] == (3, 14) else 1)' 2>/dev/null; then
            : # existing 3.14 venv — uv sync reuses it in place
        else
            _log "Removing stale pre-3.14 venv at $venv (upgrade from a pip-based install)..."
            rm -rf "$venv"
        fi
    fi

    # 1) Agent closure from ITS OWN lock. --frozen ALWAYS (the lock's
    # exclude-newer is relative; any resolving op would float pins by build
    # date). --python 3.14 so uv binds (or downloads) a 3.14 interpreter.
    _log "Installing hermes-agent[anthropic,bedrock,google] via uv sync --frozen..."
    "$uv_bin" sync --frozen --no-dev \
        --python 3.14 \
        --project "$app/hermes-agent" \
        --extra anthropic --extra bedrock --extra google

    # Freeze the agent cohort right after sync and CONSTRAIN every subsequent
    # (non-frozen) install against it, so adding webui/overlay/supervisor/memory
    # can never DOWNGRADE a pin the agent lock chose: a conflict fails loudly
    # instead of silently mutating the agent closure. Mirrors _pip_install_docker.
    # mktemp, not a fixed /tmp path: install-core runs as root on a user's
    # machine, so a predictable name would be a symlink-swap target (CWE-59).
    local agent_constraint
    agent_constraint="$(mktemp)"
    "$uv_bin" pip freeze --python "$agent_py" --exclude-editable > "$agent_constraint"

    # Also pin the non-frozen Fox layer against the committed lock when postinst
    # passes FITB_PIP_CONSTRAINTS (→ /opt/foxinthebox/requirements.lock), matching
    # the docker RUN. uv accepts repeated --constraint flags, so this stacks on
    # the agent freeze. Guarded on set+exists so a non-.deb caller is a no-op.
    local extra_constraint=()
    if [ -n "${FITB_PIP_CONSTRAINTS:-}" ] && [ -f "$FITB_PIP_CONSTRAINTS" ]; then
        extra_constraint=(--constraint "$FITB_PIP_CONSTRAINTS")
        _log "Pinning Fox layer against committed lock: $FITB_PIP_CONSTRAINTS"
    fi

    # 2) Fox-owned additions into the SAME venv (installed with uv pip install so
    # there is no resolver drift away from the agent lock's pins).
    _log "Installing hermes-webui into the agent venv..."
    if [ -f "$app/hermes-webui/requirements.txt" ]; then
        "$uv_bin" pip install --python "$agent_py" --constraint "$agent_constraint" \
            "${extra_constraint[@]}" \
            -r "$app/hermes-webui/requirements.txt"
    elif [ -f "$app/hermes-webui/setup.py" ] || \
         grep -q '^\[build-system\]' "$app/hermes-webui/pyproject.toml" 2>/dev/null; then
        "$uv_bin" pip install --python "$agent_py" --constraint "$agent_constraint" \
            "${extra_constraint[@]}" \
            -e "$app/hermes-webui"
    else
        _die "hermes-webui has no requirements.txt, setup.py, or installable pyproject.toml"
    fi

    _log "Installing fox-overlay into the agent venv..."
    "$uv_bin" pip install --python "$agent_py" --constraint "$agent_constraint" \
        "${extra_constraint[@]}" \
        -e "$FITB_OVERLAY_DIR"

    _log "Installing supervisor into the agent venv..."
    "$uv_bin" pip install --python "$agent_py" --constraint "$agent_constraint" \
        "${extra_constraint[@]}" supervisor

    # 3) Memory cohort — re-owned as first-class Fox pins because upstream DELETED
    # the agent [mem0] extra. mem0ai 2.0.18 closes GHSA-5324-3w58-qpp2 (cross-
    # tenant memory leak). The qdrant-client PIP pin (1.19.0) is deliberately
    # independent of the standalone Qdrant SERVER binary (QDRANT_VERSION).
    _log "Installing memory cohort (mem0ai + qdrant-client) into the agent venv..."
    "$uv_bin" pip install --python "$agent_py" --constraint "$agent_constraint" \
        "${extra_constraint[@]}" \
        mem0ai==2.0.18 qdrant-client==1.19.0

    rm -f "$agent_constraint"
}

# ── 10. supervisord.conf (generated — paths substituted) ──────────────────────
_write_supervisord_conf() {
    local app="$FITB_APP_DIR"
    local data="$FITB_DATA_DIR"

    local conf_path
    local venv_bin
    if [ "$FITB_CONTEXT" = "docker" ]; then
        conf_path="/etc/supervisor/supervisord.conf"
        local sock_path="/run/fitb/supervisor.sock"
        local pid_path="/run/fitb/supervisord.pid"
        # BOOT-BRICK GUARD: under uv the venv is /app/hermes-agent/.venv, NOT the
        # old ${app}/venv. If any program's PATH still pointed at ${app}/venv/bin,
        # `python`/`hermes` would resolve to the base interpreter with ZERO Fox
        # deps → ModuleNotFoundError on first import, invisible until the /health
        # timeout. The gateway, webui and mem0-migrate programs all interpolate
        # this ONE variable so the three can never drift apart again.
        venv_bin="$app/hermes-agent/.venv/bin"
    else
        conf_path="/etc/foxinthebox/supervisord.conf"
        local sock_path="/run/foxinthebox/supervisor.sock"
        local pid_path="/run/foxinthebox/supervisord.pid"
        # Bare-metal keeps the uv venv at ${app}/venv (#1039 — see _pip_install).
        venv_bin="$app/venv/bin"
    fi

    mkdir -p "$(dirname "$conf_path")"
    _log "Writing $conf_path (app=$app, data=$data)..."

    # embed-server autostart: true only when the model file exists AND its
    # hash matches at conf-write time. On the memory-off cohort a failed
    # _install_embed_model download must leave a stopped unit, not a
    # permanently-FATAL retry loop. Retry is natural: every postinst re-run
    # calls _install_embed_model again and rewrites this conf, flipping
    # autostart to true once the model lands.
    local embed_autostart="false"
    local embed_model_path="$app/models/${EMBED_MODEL_FILENAME:-}"
    if [ -n "${EMBED_MODEL_FILENAME:-}" ] && [ -f "$embed_model_path" ] && \
       echo "${EMBED_MODEL_SHA256:-}  $embed_model_path" | sha256sum -c --status 2>/dev/null; then
        embed_autostart="true"
    fi

    # BRAVE_API_KEY is deliberately NOT listed in any program's environment=
    # here (#908): a value containing a `"` or `,` would break supervisord's
    # environment= grammar even via %(ENV_x)s, since expansion happens inside the
    # double-quoted field. The gateway instead inherits BRAVE_API_KEY from the
    # process environment — the container entrypoint exports it before exec'ing
    # supervisord (which passes its own env to every child), and the desktop
    # gateway picks it up from run-with-env.sh sourcing hermes.env. Inheritance
    # never routes the value through a config grammar, so any value is safe.

    # The webui extension-script list is single-sourced here so the docker and
    # bare-metal generated confs can never drift from each other. It must stay in
    # lockstep with the Dockerfile's HERMES_WEBUI_EXTENSION_SCRIPT_URLS ENV and the
    # shipped webui_static/*.js set — the tests/container drift assertion enforces
    # that all three agree.
    local _fox_ext_scripts="/extensions/onboarding-preview.js,/extensions/fox-overlay.js,/extensions/hostname-prompt.js,/extensions/fallback-polish.js,/extensions/stream-error-retry.js,/extensions/chat-model-preselect.js,/extensions/approval-explain.js,/extensions/custom-providers.js"

    cat > "$conf_path" << SUPERVISORD_EOF
[supervisord]
nodaemon=true
user=root
logfile=${data}/logs/supervisord.log
logfile_maxbytes=10MB
logfile_backups=3
pidfile=${pid_path}
childlogdir=${data}/logs
; Baseline env inherited by every program (a program's own environment= only
; overrides the keys it lists).  MEM0_OSS_QDRANT_URL points memory at the
; bundled Qdrant server (issue #803) for gateway, webui, AND the migration
; unit alike — a single shared surface, so gateway and webui can never diverge
; into a backend split-brain.  A user can still opt back to the embedded store
; by setting MEM0_OSS_QDRANT_URL= (empty) in hermes.env: run-with-env.sh sources
; that file with `set -a` after this baseline, so the empty value wins for all
; three processes.
environment=MEM0_OSS_QDRANT_URL="http://127.0.0.1:6333"

; Unix socket must NOT live under the data volume: bind-mounting from macOS or
; Windows (Docker Desktop) breaks AF_UNIX bind() with EINVAL.
[unix_http_server]
file=${sock_path}
chmod=0770
chown=foxinthebox:foxinthebox

[supervisorctl]
serverurl=unix://${sock_path}

[rpcinterface:supervisor]
supervisor.rpcinterface_factory = supervisor.rpcinterface:make_main_rpcinterface

; ── tailscaled ────────────────────────────────────────────────────────────────
[program:tailscaled]
command=tailscaled --state=${data}/data/tailscale/tailscaled.state
user=root
autostart=true
autorestart=true
stdout_logfile=${data}/logs/tailscaled.log
stderr_logfile=${data}/logs/tailscaled.err
stdout_logfile_maxbytes=10MB
stdout_logfile_backups=3
stderr_logfile_maxbytes=10MB
stderr_logfile_backups=3
priority=10

; ── tailscale operator watchdog ───────────────────────────────────────────────
[program:ts-operator-watchdog]
command=${app}/scripts/tailscale-operator-watchdog.sh
user=root
autostart=true
autorestart=true
stdout_logfile=${data}/logs/ts-operator-watchdog.log
stderr_logfile=${data}/logs/ts-operator-watchdog.err
stdout_logfile_maxbytes=10MB
stdout_logfile_backups=3
stderr_logfile_maxbytes=10MB
stderr_logfile_backups=3
priority=15

; ── qdrant ────────────────────────────────────────────────────────────────────
[program:qdrant]
command=${app}/qdrant/qdrant --config-path ${data}/config/qdrant.yaml
user=foxinthebox
autostart=true
autorestart=true
startsecs=3
startretries=3
stdout_logfile=${data}/logs/qdrant.log
stderr_logfile=${data}/logs/qdrant.err
stdout_logfile_maxbytes=10MB
stdout_logfile_backups=3
stderr_logfile_maxbytes=10MB
stderr_logfile_backups=3
priority=20

; ── mem0 embedded → server migration (one-shot, issue #803) ───────────────────
; Runs once per boot: started after qdrant (priority 20) and before gateway
; (30) / webui (40). priority=22 + startsecs=0 order the SPAWN, not a
; completion barrier — supervisord marks this RUNNING immediately, so
; gateway/webui may start while the copy is still in flight. That is safe:
; all three write the same server collection and upserts are idempotent by
; stable point id, so a concurrent reader/writer never sees a torn state.
; It copies any embedded on-disk memories into the bundled Qdrant server, then
; drops a sentinel so subsequent boots are no-ops. autorestart=false +
; startsecs=0 + startretries=0 make this a one-shot job, not a supervised
; daemon — a clean exit is success, a nonzero exit is logged and retried on the
; next boot (the wrapper writes its sentinel only on verified success, never on
; a partial run). MEM0_OSS_QDRANT_URL is inherited from [supervisord] (a
; per-program value here would risk diverging from gateway/webui).
[program:mem0-migrate]
command=${app}/scripts/run-with-env.sh python3 -m plugins.memory.mem0_oss.migrate_store --boot
user=foxinthebox
autostart=true
autorestart=false
startsecs=0
startretries=0
stdout_logfile=${data}/logs/mem0-migrate.log
stderr_logfile=${data}/logs/mem0-migrate.err
stdout_logfile_maxbytes=10MB
stdout_logfile_backups=3
stderr_logfile_maxbytes=10MB
stderr_logfile_backups=3
environment=HOME="${app}",PYTHONPATH="${data}/apps/hermes-agent",PATH="${venv_bin}:/usr/local/bin:/usr/bin:/bin",HERMES_HOME="${data}/data/hermes",HERMES_ENV_PATH="${data}/config/hermes.env",MEM0_TELEMETRY="False"
priority=22

; ── embed-server (local embeddings for mem0 memory) ───────────────────────────
; Serves the pinned embedding model (see embed-model.lock) over the OpenAI-compat
; /v1/embeddings endpoint, loopback only. autostart is computed at conf-write
; time: true iff the model file is present and hash-verified.
[program:embed-server]
command=${app}/llama-cpp/llama-server -m ${app}/models/${EMBED_MODEL_FILENAME} --embedding --host 127.0.0.1 --port 8644 -c 8192 -t 2 --sleep-idle-seconds 120
user=foxinthebox
autostart=${embed_autostart}
autorestart=true
startretries=2
stdout_logfile=${data}/logs/embed-server.log
stderr_logfile=${data}/logs/embed-server.err
stdout_logfile_maxbytes=10MB
stdout_logfile_backups=3
stderr_logfile_maxbytes=10MB
stderr_logfile_backups=3
priority=25

; ── hermes gateway ────────────────────────────────────────────────────────────
[program:hermes-gateway]
command=/usr/bin/nice -n 10 ${app}/scripts/run-with-env.sh python -m hermes_cli.main gateway run --replace
user=foxinthebox
autostart=true
autorestart=true
stdout_logfile=${data}/logs/hermes-gateway.log
stderr_logfile=${data}/logs/hermes-gateway.err
stdout_logfile_maxbytes=10MB
stdout_logfile_backups=3
stderr_logfile_maxbytes=10MB
stderr_logfile_backups=3
environment=HOME="${app}",PYTHONPATH="${data}/apps/hermes-agent",PATH="${venv_bin}:/usr/local/bin:/usr/bin:/bin",HERMES_HOME="${data}/data/hermes",HERMES_ENV_PATH="${data}/config/hermes.env",MEM0_TELEMETRY="False"
priority=30

; ── hermes webui ──────────────────────────────────────────────────────────────
[program:hermes-webui]
command=${app}/scripts/run-with-env.sh python ${data}/apps/hermes-webui/server.py
user=foxinthebox
autostart=true
autorestart=true
stdout_logfile=${data}/logs/hermes-webui.log
stderr_logfile=${data}/logs/hermes-webui.err
stdout_logfile_maxbytes=10MB
stdout_logfile_backups=3
stderr_logfile_maxbytes=10MB
stderr_logfile_backups=3
environment=HOME="${app}",PYTHONPATH="${data}/apps/hermes-webui",HERMES_WEBUI_HOST="0.0.0.0",HERMES_WEBUI_AGENT_DIR="${data}/apps/hermes-agent",HERMES_WEBUI_STATE_DIR="${data}/state/webui",HERMES_HOME="${data}/data/hermes",ONBOARDING_PATH="${data}/config/onboarding.json",PATH="${venv_bin}:/usr/local/bin:/usr/bin:/bin",HERMES_ENV_PATH="${data}/config/hermes.env",SUPERVISORD_CONF="${conf_path}",HERMES_WEBUI_EXTENSION_DIR="${app}/fox-overlay/webui_static",HERMES_WEBUI_EXTENSION_SCRIPT_URLS="${_fox_ext_scripts}",HERMES_WEBUI_EXTENSION_STYLESHEET_URLS="/extensions/fox-in-the-box.css",MEM0_TELEMETRY="False"
priority=40

; ── llama-server (local AI fallback — autostart=false) ───────────────────────
[program:llama-server]
command=${app}/llama-cpp/llama-server -m ${data}/models/microsoft_Phi-4-mini-instruct-Q4_K_M.gguf --host 127.0.0.1 --port 8643 -c 4096 -t 4 --sleep-idle-seconds 60
user=foxinthebox
autostart=false
autorestart=true
startretries=2
stdout_logfile=${data}/logs/llama-server.log
stderr_logfile=${data}/logs/llama-server.err
stdout_logfile_maxbytes=10MB
stdout_logfile_backups=3
stderr_logfile_maxbytes=10MB
stderr_logfile_backups=3
priority=50
SUPERVISORD_EOF

    _log "supervisord.conf written."
}

# ── Main ──────────────────────────────────────────────────────────────────────
if [ "$FITB_SKIP_BINARIES" != "1" ]; then
    _install_qdrant
    _install_llama_server
    # Must run before _write_supervisord_conf: the conf's embed-server
    # autostart is computed from the model's presence + hash.
    _install_embed_model
fi

_sync_hermes_repos
_apply_patches
_install_webui_branding
_install_memory_plugins
_apply_removals
_pip_install
_write_supervisord_conf

_log "Fox in the Box install complete (v${FITB_VERSION})."
