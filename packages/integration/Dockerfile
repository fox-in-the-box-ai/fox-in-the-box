# syntax=docker/dockerfile:1

# ── uv binary stage (build-time only) ─────────────────────────────────────────
# The uv binary is COPYd into the runtime stage below and drives install-core's
# `uv sync --frozen` / `uv pip install`. uv is MANDATORY (see the runtime stage).
# Pinned by DIGEST, not just tag: a variable cannot be expanded in a
# `COPY --from=<image:tag>` reference, so uv must come from a NAMED stage, and
# the digest is the real supply-chain pin (the tag is a readable label). Bump
# UV_VERSION and UV_DIGEST together after verifying the new manifest. Build-time
# only — uv is never invoked on the boot path.
#
# KEEP IN LOCKSTEP with packages/deb/build.sh, which pins the SAME uv release by
# standalone-tarball sha256 for the .deb payload. Bump UV_VERSION here and the
# tarball hashes there together so the container and .deb install paths can't
# drift.
ARG UV_VERSION=0.12.3
ARG UV_DIGEST=sha256:2d890623d310b57771ce840f0da5eed5fc6d657da05ffaa45d82797b53fa3abc
FROM ghcr.io/astral-sh/uv:${UV_VERSION}@${UV_DIGEST} AS uvbin

FROM python:3.14-slim

# ── build args ────────────────────────────────────────────────────────────────
# QA fix (v0.4.7 verification, Phase 0): TARGETARCH is automatically set by
# BuildKit based on the target platform (--platform linux/arm64 → "arm64",
# linux/amd64 → "amd64"). Previously this line had a default value
# `=amd64` which OVERRODE BuildKit's auto-injection — so on every arm64
# build (including the multi-arch CI matrix), TARGETARCH stuck as "amd64"
# and we downloaded the x86_64 tarballs for both qdrant and llama-server
# into the arm64 image. qdrant happened to keep working via Rosetta
# emulation on Apple Silicon; llama-server failed with
#   "rosetta error: failed to open elf at /lib64/ld-linux-x86-64.so.2"
# meaning the entire local-fallback feature (issue #9, shipped in
# v0.4.1) was silently broken on Apple Silicon since launch. Removing
# the default lets BuildKit's value flow through. If the variable IS
# unset (some non-buildkit pathway), the case statements default to x64
# anyway, so this change cannot make non-buildkit builds worse.
ARG TARGETARCH
# Pin QDRANT_VERSION deliberately. This server IS dialed by a version-coupled
# client: the mem0_oss plugin's Qdrant server mode (MEM0_OSS_QDRANT_*) connects
# over HTTP through qdrant-client (mem0ai 2.0.10 requires >=1.12.0; currently
# resolves to 1.19.x), whose recall path calls
# POST /collections/{c}/points/query (query_points, added server-side in
# Qdrant 1.10). The old v1.9.4 pin 404'd on every recall/search against that
# endpoint. Keep the server minor in lockstep with the resolved client minor
# (1.19.x) so the query API and wire format match; bump both together. musl
# static binaries for x86_64 and aarch64 are published for this tag (verified
# on the release). Do NOT use "latest" in production builds.
ARG QDRANT_VERSION=v1.19.1
# Pin LLAMACPP_VERSION — daily build tags on ggml-org/llama.cpp ship pre-built
# CPU binaries for both ubuntu-x64 and ubuntu-arm64. Avoid "latest"; pick a
# tested tag and bump deliberately. (#9)
ARG LLAMACPP_VERSION=b9026
# FITB_VERSION: written to /app/version.txt for migrations and display.
# hermes-agent / hermes-webui are copied from forks/ at build time (requires submodules).
ARG FITB_VERSION=v0.1.0
ARG FITB_RUNTIME_VERSION=unknown
# FITB_DEV=1: runtime uses bind-mounted repos under /root/.hermes/ (see dev-init.sh).
ARG FITB_DEV=0

# ── system dependencies ───────────────────────────────────────────────────────
# libgomp1 + libcurl4 are runtime deps for the bundled llama.cpp llama-server
# binary (issue #9). Both are small (libgomp1 ~150 KB, libcurl4 ~400 KB).
# openssh-client gives agents ssh/scp/sftp for remote host management and
# git-over-ssh (subagent VPS ops, demo box rollouts); rsync pairs with it
# for the vps-patch-sync flow. Baking BOTH keeps the entrypoint tool-heal
# a true no-op on fresh images (~15-20 MB installed with the krb5/gnutls
# dependency train — shared in part with git).
#
# `upgrade -y` first: the python:3.14-slim base is a point-in-time
# snapshot, and without it Debian security fixes published after that
# snapshot never reach the image — this was most of the fixable Trivy
# backlog (#755). Tailscale and Node track their own apt repos below, so
# each rebuild already pulls their current versions.
RUN apt-get update && apt-get upgrade -y && apt-get install -y --no-install-recommends \
        curl \
        ca-certificates \
        gnupg \
        git \
        lsb-release \
        iproute2 \
        iptables \
        libgomp1 \
        libcurl4 \
        openssh-client \
        rsync \
    && rm -rf /var/lib/apt/lists/*

# ── Node.js (LTS) — required for npx-based MCP servers (e.g. Brave Search) ───
# Upgrade npm to latest after the apt install: the npm bundled with the LTS
# nodejs package (11.19.0) ships vulnerable bundled deps — brace-expansion
# 5.0.7 (CVE-2026-14257, CVE-2026-69152), ip-address 10.2.0 (CVE-2026-69192),
# tar 7.5.19 (CVE-2026-73566). npm 12.x bundles the fixed versions
# (brace-expansion 5.0.9, ip-address 10.5.0, tar 7.5.22), so upgrading npm at
# its real control point clears all four — no .trivyignore needed. Rebuild-
# driven, like the LTS node pull itself.
RUN curl -fsSL https://deb.nodesource.com/setup_lts.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && npm install -g npm@latest \
    && rm -rf /var/lib/apt/lists/*

# ── Tailscale ─────────────────────────────────────────────────────────────────
RUN curl -fsSL "https://pkgs.tailscale.com/stable/debian/$(lsb_release -cs).noarmor.gpg" \
        | tee /usr/share/keyrings/tailscale-archive-keyring.gpg >/dev/null \
    && curl -fsSL "https://pkgs.tailscale.com/stable/debian/$(lsb_release -cs).tailscale-keyring.list" \
        | tee /etc/apt/sources.list.d/tailscale.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends tailscale \
    && rm -rf /var/lib/apt/lists/*

# ── uv (build-time Python package manager) ────────────────────────────────────
# The Hermes apps are installed by install-core.sh via `uv sync --frozen` on the
# agent's own uv.lock (+ a Fox-owned `uv pip install` for webui/overlay/
# supervisor and the mem0ai/qdrant-client memory cohort). uv is MANDATORY, not a
# preference: the agent at v0.23.6 pins its core deps behind `[tool.uv]
# override-dependencies` (Pillow 13.0.0 over browser-harness's 12.3.0,
# cryptography 50.0.2 over alibabacloud's <49 cap, pynacl>=1.6 over discord.py's
# <1.6) that pip cannot read — a pip install silently re-admits the vulnerable
# Pillow 12.3.0 + pynacl 1.5.0. `--frozen` is used everywhere (the lock's
# exclude-newer is relative, so any resolving op would float pins by build date).
#
# This supersedes the former `pip install ... "setuptools>=78.1.1"` floor
# (CVE-2025-47273, #897c): under uv the venv is built from the frozen lock, so
# the resolver + lock own the floor; there is no image-level setuptools to pin.
# supervisor is no longer pip-installed here either — it rides the Fox-owned
# `uv pip install` in install-core.sh (same venv as the apps).
COPY --from=uvbin /uv /uvx /usr/local/bin/

# ── Qdrant binary ─────────────────────────────────────────────────────────────
RUN set -eux; \
    mkdir -p /app/qdrant; \
    case "${TARGETARCH:-amd64}" in \
        arm64) ARCH="aarch64" ;; \
        *)     ARCH="x86_64"  ;; \
    esac; \
    if [ "${QDRANT_VERSION}" = "latest" ]; then \
        QDRANT_VERSION=$(curl -fsSL -o /dev/null -w '%{url_effective}' \
            https://github.com/qdrant/qdrant/releases/latest \
            | sed 's|.*/tag/||'); \
    fi; \
    curl -fsSL \
        "https://github.com/qdrant/qdrant/releases/download/${QDRANT_VERSION}/qdrant-${ARCH}-unknown-linux-musl.tar.gz" \
        | tar -xzf - -C /app/qdrant; \
    chmod +x /app/qdrant/qdrant

# ── llama.cpp llama-server binary ─────────────────────────────────────────────
# Bundled per-arch CPU build. Used by issue #9's local-fallback runtime —
# llama-server speaks /v1/chat/completions, /v1/models, /v1/embeddings
# (drop-in OpenAI-compat). Tarball ships its own .so files; llama-server's
# RUNPATH=$ORIGIN makes them resolve from /app/llama-cpp without any
# LD_LIBRARY_PATH gymnastics.
#
# The supervisord [program:llama-server] block is autostart=false and only
# spawns when api/local_fallback.py decides the user has opted in AND the
# model file (#10's download manager) is present. No idle RAM cost when
# the user hasn't enabled local fallback.
RUN set -eux; \
    mkdir -p /app/llama-cpp; \
    case "${TARGETARCH:-amd64}" in \
        arm64) ARCH_SUFFIX="arm64" ;; \
        *)     ARCH_SUFFIX="x64"  ;; \
    esac; \
    curl -fsSL \
        "https://github.com/ggml-org/llama.cpp/releases/download/${LLAMACPP_VERSION}/llama-${LLAMACPP_VERSION}-bin-ubuntu-${ARCH_SUFFIX}.tar.gz" \
        | tar -xzf - -C /app/llama-cpp --strip-components=1; \
    chmod +x /app/llama-cpp/llama-server

# ── embedding model (mem0 local embedder — served by [program:embed-server]) ──
# The URL / sha256 / filename live ONLY in embed-model.lock (single source of
# truth for the model pin). The lock is COPYd to /tmp/ deliberately: it must
# sit beside install-core.sh — which also runs from /tmp during this build —
# because install-core sources it via "$(dirname "$0")/embed-model.lock".
# The GGUF is arch-independent; the llama-server binary above serves it.
# Placed with the stable binary layers (qdrant / llama-server) so overlay and
# app-source edits don't bust this ~95 MB download layer.
COPY packages/integration/embed-model.lock /tmp/embed-model.lock
RUN set -eux; \
    . /tmp/embed-model.lock; \
    mkdir -p /app/models; \
    curl -fsSL "$EMBED_MODEL_URL" -o "/app/models/$EMBED_MODEL_FILENAME"; \
    echo "$EMBED_MODEL_SHA256  /app/models/$EMBED_MODEL_FILENAME" | sha256sum -c

# ── non-root user ─────────────────────────────────────────────────────────────
RUN useradd -r -s /bin/bash -d /app foxinthebox \
    && mkdir -p /data \
    && chown -R foxinthebox:foxinthebox /app /data \
    && (getent group tailscale >/dev/null && usermod -aG tailscale foxinthebox || true)

# Marker for Hermes WebUI: bind behavior / container hints (see hermes-webui server.py)
RUN printf '1\n' > /.within_container

# ── default configs and version ───────────────────────────────────────────────
# Note: supervisord.conf is generated by install-core.sh (see below), not COPYd.
COPY packages/integration/default-configs/ /app/defaults/
COPY packages/integration/app-root/version.txt /app/version.txt
# Overwrite version.txt with the build-arg value (migrations / display).
RUN echo "${FITB_VERSION}" > /app/version.txt
RUN echo "${FITB_RUNTIME_VERSION}" > /app/runtime_version.txt

# ── migration scripts ─────────────────────────────────────────────────────────
COPY packages/integration/scripts/ /app/scripts/
RUN chmod +x /app/scripts/*.sh

# ── Hermes app source (git submodules — init before build) ─────────────────────
COPY forks/hermes-agent /app/hermes-agent
COPY forks/hermes-webui /app/hermes-webui

# ── Fox overlay COPY (static assets + patches + Python package) ───────────────
# COPYd before install-core.sh so the overlay is available as FITB_OVERLAY_DIR.
# Placed after the upstream forks COPY so overlay-only edits don't bust the
# (slow) forks+uv layer cache.
COPY packages/fox-overlay /app/fox-overlay

# ── requirements.lock (merged freeze — build constraint + CI lock-gate baseline) ─
# Fox-owned merged freeze of the real built image (agent uv.lock cohort + the
# Fox-added webui/overlay/supervisor/memory cohort). It is consumed two ways:
#   1. As a --constraint on the non-frozen Fox layer (webui/overlay/supervisor +
#      mem0ai/qdrant-client), wired via FITB_PIP_CONSTRAINTS in the install-core
#      RUN below. Without it, mem0's transitive deps (e.g. posthog) float to
#      latest-compatible at build time and drift the baked venv off the lock. The
#      agent cohort stays frozen via its OWN uv.lock (`uv sync --frozen`) and does
#      not read this constraint.
#   2. As the baseline the CI "Verify lock consistency" gate diffs against the
#      live `uv pip freeze` of the baked venv.
# Regenerate from the built image: see packages/integration/requirements.lock header.
COPY packages/integration/requirements.lock /app/requirements.lock

# ── install-core.sh — patches, uv install, supervisord.conf ───────────────────
# Single source of truth for all install logic (shared with .deb postinst).
# Runs in Docker context: repos already COPYd, binaries handled in separate
# layers above (FITB_SKIP_BINARIES=1). The docker branch of _pip_install builds
# the venv at /app/hermes-agent/.venv via uv.
ARG FITB_DISABLE_WEBUI_OVERLAY=0
ARG FITB_DISABLE_AGENT_OVERLAY=0
COPY packages/install-core/install-core.sh /tmp/install-core.sh
# UV_COMPILE_BYTECODE=1 + the uv cache mount restore two behaviours the pip path
# gave us for free before the py3.14+uv migration (#1043):
#   • bytecode: uv does NOT precompile .pyc by default (pip did). Without it the
#     heavy agent import closure recompiles .pyc on every fresh container boot
#     and lands on the 45s-warn/90s-fail startup gate. The var makes uv bake .pyc
#     INTO the venv at /app/hermes-agent/.venv — a normal /app image layer, NOT
#     the cache mount below.
#   • cache: uv's download cache (/root/.cache/uv, root's XDG default) otherwise
#     commits into the image layer (~100 MB+); the BuildKit cache mount keeps it
#     out of the committed layer and speeds rebuilds (preferred over
#     `uv cache clean`). The bare-metal pip path uses --no-cache-dir for this.
RUN --mount=type=cache,target=/root/.cache/uv set -eux; \
    chmod +x /tmp/install-core.sh; \
    UV_COMPILE_BYTECODE=1 \
    FITB_APP_DIR=/app \
    FITB_CONTEXT=docker \
    FITB_SKIP_BINARIES=1 \
    FITB_OVERLAY_DIR=/app/fox-overlay \
    FITB_PIP_CONSTRAINTS=/app/requirements.lock \
    FITB_DISABLE_WEBUI_OVERLAY=${FITB_DISABLE_WEBUI_OVERLAY} \
    FITB_DISABLE_AGENT_OVERLAY=${FITB_DISABLE_AGENT_OVERLAY} \
    bash /tmp/install-core.sh; \
    rm /tmp/install-core.sh /tmp/embed-model.lock; \
    chown -R foxinthebox:foxinthebox /app/hermes-agent /app/hermes-webui /app/fox-overlay

ENV HERMES_WEBUI_EXTENSION_DIR=/app/fox-overlay/webui_static \
    HERMES_WEBUI_EXTENSION_SCRIPT_URLS=/extensions/onboarding-preview.js,/extensions/fox-overlay.js,/extensions/hostname-prompt.js,/extensions/fallback-polish.js,/extensions/stream-error-retry.js,/extensions/chat-model-preselect.js,/extensions/approval-explain.js,/extensions/custom-providers.js \
    HERMES_WEBUI_EXTENSION_STYLESHEET_URLS=/extensions/fox-in-the-box.css

# ── entrypoint (full version — replaces Task 03 stub) ─────────────────────────
COPY packages/integration/entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

# ── runtime ───────────────────────────────────────────────────────────────────
ENV FITB_DEV=${FITB_DEV}
# Persist the overlay-disable flag (ARG above is build-scoped only) so the
# entrypoint can honor it at runtime: a FITB_DISABLE_AGENT_OVERLAY=1 build must
# boot vanilla Hermes (no Fox SOUL seed), per §19.4 additive & removable.
ENV FITB_DISABLE_AGENT_OVERLAY=${FITB_DISABLE_AGENT_OVERLAY}
# mem0's bundled PostHog telemetry stays off at every process boundary. The
# image-level ENV covers processes outside supervisord's environment= lines
# and the entrypoint's export (e.g. docker exec sessions).
ENV MEM0_TELEMETRY=False
VOLUME ["/data"]
EXPOSE 8787

# Image-level health probe for orchestrators (compose service_healthy, Swarm,
# `docker ps`). Probes the shallow /health (process-up) endpoint, NOT /readyz
# (deep dependency snapshot) — deep readiness is left to external Fleet/DO
# probing. The 45s start-period covers qdrant + the one-shot mem0 migration
# cold boot on top of the ~6-9s webui start before failures count. The full
# grace before the container can flip to unhealthy is start-period +
# retries*interval = 45 + 3*30 = 135s, which sits under the entrypoint's own
# 240s /health budget and above the CI 90s startup-fail ship ceiling — keep
# that 135s effective window above the ship ceiling if these knobs change. (#884)
HEALTHCHECK --interval=30s --timeout=8s --start-period=45s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8787/health || exit 1

ENTRYPOINT ["/app/entrypoint.sh"]
