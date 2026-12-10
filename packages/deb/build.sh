#!/usr/bin/env bash
# build.sh — Build a Fox in the Box .deb package
# Usage: bash packages/deb/build.sh [amd64|arm64]
# Output: dist/foxinthebox_<version>_<arch>.deb
set -euo pipefail

ARCH="${1:-amd64}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VERSION="$(cat "$REPO_ROOT/VERSION")"
PKGNAME="foxinthebox_${VERSION}_${ARCH}"
BUILDDIR="$(mktemp -d)"
UV_STAGE="$(mktemp -d)"

_log()  { echo "[deb-build] $*"; }
_die()  { echo "[deb-build] ERROR: $*" >&2; exit 1; }

trap 'rm -rf "$BUILDDIR" "$UV_STAGE"' EXIT

_log "Building $PKGNAME.deb from $REPO_ROOT..."

# ── Directory structure ───────────────────────────────────────────────────────
mkdir -p "$BUILDDIR/DEBIAN"
mkdir -p "$BUILDDIR/opt/foxinthebox/scripts"
mkdir -p "$BUILDDIR/opt/foxinthebox/defaults"
mkdir -p "$BUILDDIR/opt/foxinthebox/fox-overlay"
mkdir -p "$BUILDDIR/etc/foxinthebox"
mkdir -p "$BUILDDIR/lib/systemd/system"

APPDIR="$BUILDDIR/opt/foxinthebox"

# ── Bundle app files ──────────────────────────────────────────────────────────
# Runtime scripts first (run-with-env.sh, migrate.sh, tailscale-operator-watchdog.sh)
cp -r "$REPO_ROOT/packages/integration/scripts/." "$APPDIR/scripts/"
# install-core.sh and preflight.sh overlay on top
cp "$REPO_ROOT/packages/install-core/install-core.sh" "$APPDIR/install-core.sh"
cp "$REPO_ROOT/packages/install-core/preflight.sh"    "$APPDIR/scripts/preflight.sh"
# embed-model.lock must sit beside install-core.sh — it sources the lock via
# "$(dirname "$0")/embed-model.lock" (single source of truth for the embed
# model pin; the GGUF itself is downloaded by postinst, not shipped).
cp "$REPO_ROOT/packages/integration/embed-model.lock" "$APPDIR/embed-model.lock"
# uv/pip constraints file for the bare-metal venv — the same pin set the
# container build uses (now resolved under Python 3.14). postinst passes it to
# install-core as FITB_PIP_CONSTRAINTS unconditionally (mirroring the Dockerfile
# RUN): it constrains only the non-frozen Fox layer (webui/overlay/supervisor +
# mem0ai/qdrant-client); the agent cohort stays frozen via its own uv.lock.
cp "$REPO_ROOT/packages/integration/requirements.lock" "$APPDIR/requirements.lock"
chmod +x "$APPDIR/install-core.sh" "$APPDIR/scripts/"*.sh 2>/dev/null || true

# Default configs
cp -r "$REPO_ROOT/packages/integration/default-configs/." "$APPDIR/defaults/"

# Fox overlay (Python package + patches + static assets + versions.toml)
cp -r "$REPO_ROOT/packages/fox-overlay/." "$APPDIR/fox-overlay/"

# Version file
echo "$VERSION" > "$APPDIR/version.txt"

# ── uv binary (build-time Python toolchain for the bare-metal venv) ───────────
# install-core.sh's bare-metal path provisions the venv with `uv sync --frozen`
# + `uv pip install`, mirroring the container. uv owns the Python 3.14
# interpreter — there is no python3.14 apt package on Ubuntu 22.04/24.04, so the
# pinned uv binary ships inside the .deb and uv-managed downloads supply the
# interpreter at install time.
#
# KEEP IN LOCKSTEP with packages/integration/Dockerfile (ARG UV_VERSION /
# UV_DIGEST). The container pins the uv OCI image by digest; the .deb pins the
# standalone release tarball by sha256 — two artifacts of the SAME uv release.
# Bump UV_VERSION and the hashes here together with the Dockerfile so the
# container and .deb install paths can never drift.
UV_VERSION="0.12.3"
case "$ARCH" in
    amd64) UV_TARBALL_ARCH="x86_64";  UV_SHA256="600cf9a742aca00d292673b16b5acffaa7b8c269a364ad0c2e79498dcb1fe101" ;;
    arm64) UV_TARBALL_ARCH="aarch64"; UV_SHA256="bb66cb52e7b1823aed1183630d8d8e5c958840d584a4c55ec10a4cfc168dcca2" ;;
    *)     _die "unsupported arch '$ARCH' (expected amd64 or arm64)" ;;
esac
UV_TARBALL="uv-${UV_TARBALL_ARCH}-unknown-linux-gnu.tar.gz"
_log "Staging uv $UV_VERSION ($UV_TARBALL_ARCH) into payload..."
curl -fsSL "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/${UV_TARBALL}" \
    -o "$UV_STAGE/$UV_TARBALL"
echo "${UV_SHA256}  $UV_STAGE/$UV_TARBALL" | sha256sum -c -
# Extract only `uv`. The tarball also carries `uvx` (the ephemeral tool runner),
# which the install path never calls, so it is intentionally not staged into the
# .deb; the container COPYs both because they ride the base uv image together.
tar -xzf "$UV_STAGE/$UV_TARBALL" -C "$UV_STAGE" \
    "uv-${UV_TARBALL_ARCH}-unknown-linux-gnu/uv"
mkdir -p "$APPDIR/bin"
cp "$UV_STAGE/uv-${UV_TARBALL_ARCH}-unknown-linux-gnu/uv" "$APPDIR/bin/uv"
chmod +x "$APPDIR/bin/uv"
_log "uv staged at /opt/foxinthebox/bin/uv"

# ── DEBIAN control files ──────────────────────────────────────────────────────
SIZE_KB=$(du -sk "$BUILDDIR" | cut -f1)

sed \
    -e "s/__VERSION__/$VERSION/g" \
    -e "s/__ARCH__/$ARCH/g" \
    -e "s/__SIZE_KB__/$SIZE_KB/g" \
    "$REPO_ROOT/packages/deb/control/control" \
    > "$BUILDDIR/DEBIAN/control"

for f in postinst prerm postrm; do
    cp "$REPO_ROOT/packages/deb/control/$f" "$BUILDDIR/DEBIAN/$f"
    chmod 755 "$BUILDDIR/DEBIAN/$f"
done

# ── Systemd units ─────────────────────────────────────────────────────────────
for tmpl in "$REPO_ROOT/packages/deb/templates/"*.tmpl; do
    name="$(basename "$tmpl" .tmpl)"
    sed -e "s|__APP_DIR__|/opt/foxinthebox|g" \
        -e "s|__DATA_DIR__|/opt/foxinthebox/.foxinthebox|g" \
        "$tmpl" > "$BUILDDIR/lib/systemd/system/$name"
done

# ── Build the .deb ────────────────────────────────────────────────────────────
mkdir -p "$REPO_ROOT/dist"
OUT="$REPO_ROOT/dist/$PKGNAME.deb"
dpkg-deb --build --root-owner-group "$BUILDDIR" "$OUT"

_log "Built: $OUT"
dpkg-deb --info "$OUT" | grep -E 'Package|Version|Architecture|Installed-Size'
