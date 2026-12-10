#!/usr/bin/env bash
# test_deb_install.sh — Smoke test: install .deb in ubuntu:22.04 + ubuntu:24.04,
# verify package integrity.
#
# Scope: verifies dpkg install succeeds, dependencies resolve, and installed
# files are present. Does NOT verify service start — the test container has no
# systemd, so foxinthebox.service cannot run. Full service testing requires a
# VM or bare-metal machine.
#
# Two base-image legs (ubuntu:22.04 + ubuntu:24.04): since the Python 3.14 + uv
# migration (#1039), uv owns the interpreter — it provisions a managed CPython
# 3.14 for the venv regardless of the host Python the base image ships. Both
# legs therefore exercise the SAME install path and must resolve identically;
# running both guards against a base-image-specific regression in the uv path.
# The venv lives at /opt/foxinthebox/venv and has no pip (uv-managed), so the
# assertions probe venv/bin/python + venv/bin/supervisord, not pip.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

echo "[test-deb] Building .deb..."
bash "$REPO_ROOT/packages/deb/build.sh" amd64

DEB="$(ls "$REPO_ROOT/dist/foxinthebox_"*"_amd64.deb" 2>/dev/null | head -1)"
[ -f "$DEB" ] || { echo "[test-deb] ERROR: no .deb found in dist/"; exit 1; }
echo "[test-deb] Built: $DEB"

# Shared in-container assertions (both legs). Kept in one string so the two
# legs cannot drift apart.
ASSERTIONS='
        set -euo pipefail
        export DEBIAN_FRONTEND=noninteractive
        apt-get update -q
        apt-get install -y -q /debs/foxinthebox_*_amd64.deb

        echo "--- Verify installed files ---"
        [ -f /opt/foxinthebox/install-core.sh ] || { echo "FAIL: install-core.sh missing"; exit 1; }
        [ -f /opt/foxinthebox/version.txt ]     || { echo "FAIL: version.txt missing"; exit 1; }
        [ -d /opt/foxinthebox/fox-overlay ]      || { echo "FAIL: fox-overlay missing"; exit 1; }
        [ -f /opt/foxinthebox/scripts/preflight.sh ] || { echo "FAIL: preflight.sh missing"; exit 1; }
        [ -f /lib/systemd/system/foxinthebox.service ] || { echo "FAIL: systemd unit missing"; exit 1; }

        echo "--- Verify foxinthebox user ---"
        id foxinthebox || { echo "FAIL: foxinthebox user not created"; exit 1; }

        echo "--- Verify the uv venv works AS the runtime user (catches a /root-trapped interpreter) ---"
        [ -x /opt/foxinthebox/venv/bin/supervisord ] || { echo "FAIL: supervisord not found in venv"; exit 1; }
        # The gateway/webui run as foxinthebox. Probe the interpreter under THAT
        # principal (not root): a managed CPython that uv dropped under /root
        # (0700, untraversable by foxinthebox) fails here instead of silently at
        # first boot — a root -x check would follow the symlink and pass falsely.
        # The import also proves the native-extension wheels (protobuf /
        # pydantic-core / qdrant-client) load under the uv-managed Python 3.14,
        # which replaces the old protobuf version probe.
        runuser -u foxinthebox -- env HOME=/opt/foxinthebox MEM0_TELEMETRY=False \
            /opt/foxinthebox/venv/bin/python -c "import hermes_cli, mem0, qdrant_client, google.protobuf" \
            && echo "PASS: venv imports load as foxinthebox under managed 3.14" \
            || { echo "FAIL: venv interpreter/imports not usable as foxinthebox (interpreter may be trapped under /root, or a wheel failed to load)"; exit 1; }

        echo "--- Verify embedding model + embed-server wiring (mem0 local embedder) ---"
        [ -f /opt/foxinthebox/embed-model.lock ] || { echo "FAIL: embed-model.lock missing from payload"; exit 1; }
        . /opt/foxinthebox/embed-model.lock
        [ -n "${EMBED_MODEL_FILENAME:-}" ] || { echo "FAIL: embed-model.lock has no EMBED_MODEL_FILENAME"; exit 1; }

        CONF=/etc/foxinthebox/supervisord.conf
        [ -f "$CONF" ] || { echo "FAIL: generated supervisord.conf missing"; exit 1; }
        grep -q "^\[program:embed-server\]" "$CONF" || { echo "FAIL: [program:embed-server] missing from generated supervisord.conf"; exit 1; }
        sed -n "/^\[program:hermes-gateway\]/,/^\[/p" "$CONF" | grep -q "MEM0_TELEMETRY" || \
            { echo "FAIL: MEM0_TELEMETRY missing from the hermes-gateway environment in generated supervisord.conf"; exit 1; }

        EMBED_BLOCK=$(sed -n "/^\[program:embed-server\]/,/^\[/p" "$CONF")
        MODEL=/opt/foxinthebox/models/$EMBED_MODEL_FILENAME
        if [ -f "$MODEL" ]; then
            echo "$EMBED_MODEL_SHA256  $MODEL" | sha256sum -c - || { echo "FAIL: embedding model sha256 mismatch vs embed-model.lock"; exit 1; }
            echo "$EMBED_BLOCK" | grep -q "^autostart=true" || { echo "FAIL: model present + verified but embed-server autostart is not true"; exit 1; }
            echo "PASS: embedding model present, hash-verified, embed-server autostart=true"
        else
            # postinst download warn-and-continue path (design §1.2): the unit
            # must stay stopped (autostart=false), never a FATAL retry loop.
            # ::warning:: surfaces as a GitHub Actions annotation (stdout is
            # forwarded through docker run) so a persistently failing GGUF
            # download is visible in CI, not buried in the log.
            echo "::warning::test-deb: embedding model was not downloaded by postinst (warn-and-continue path) — asserting autostart=false instead; investigate the GGUF release asset if this persists"
            echo "WARN: embedding model not downloaded — asserting the autostart=false path"
            echo "$EMBED_BLOCK" | grep -q "^autostart=false" || { echo "FAIL: model absent but embed-server autostart is not false"; exit 1; }
            echo "PASS: model absent, embed-server correctly left autostart=false"
        fi

        echo "PASS: package installed, files present, user created"
'

echo "[test-deb] Installing in ubuntu:22.04 container (uv resolves identically; base Python irrelevant)..."
docker run --rm \
    -v "$REPO_ROOT/dist:/debs:ro" \
    ubuntu:22.04 bash -c "$ASSERTIONS"

echo "[test-deb] Installing in ubuntu:24.04 container (uv resolves identically; base Python irrelevant)..."
docker run --rm \
    -v "$REPO_ROOT/dist:/debs:ro" \
    ubuntu:24.04 bash -c "$ASSERTIONS"

echo "[test-deb] PASS"
