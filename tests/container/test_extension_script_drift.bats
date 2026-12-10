#!/usr/bin/env bats
# tests/container/test_extension_script_drift.bats
# Run: bats tests/container/test_extension_script_drift.bats
#
# Drift gate (#1032): the webui extension-script list is spelled in three
# places that must never diverge —
#   1. the Dockerfile ENV HERMES_WEBUI_EXTENSION_SCRIPT_URLS (the container
#      runtime's injected set);
#   2. the install-core.sh _fox_ext_scripts var, single-sourced into the
#      generated supervisord conf for both the docker and bare-metal contexts;
#   3. the shipped packages/fox-overlay/webui_static/*.js files, MINUS the
#      setup.* onboarding-wizard page (setup.js is served as its own /setup
#      route, not injected as an extension — so it is excluded from the subset).
# A new extension that lands in one site but not the others silently fails to
# inject (or 404s) at runtime; this test fails the moment the three disagree.

REPO_ROOT="$BATS_TEST_DIRNAME/../.."
DOCKERFILE="$REPO_ROOT/packages/integration/Dockerfile"
INSTALL_CORE="$REPO_ROOT/packages/install-core/install-core.sh"
WEBUI_STATIC="$REPO_ROOT/packages/fox-overlay/webui_static"

# Sorted, unique basenames of every /extensions/<name>.js token read on stdin.
_ext_js_basenames() {
  grep -oE '/extensions/[A-Za-z0-9._-]+\.js' \
    | sed 's#^/extensions/##' \
    | sort -u
}

@test "#1032 drift: Dockerfile ENV, install-core, and shipped .js extension sets agree" {
  local dockerfile_set installcore_set shipped_set

  dockerfile_set=$(
    grep 'HERMES_WEBUI_EXTENSION_SCRIPT_URLS' "$DOCKERFILE" | _ext_js_basenames
  )
  installcore_set=$(
    grep '_fox_ext_scripts=' "$INSTALL_CORE" | _ext_js_basenames
  )
  # The injected extensions are the webui_static .js files minus the setup
  # wizard page (served at /setup, never injected via SCRIPT_URLS).
  shipped_set=$(
    cd "$WEBUI_STATIC" && ls -1 ./*.js | sed 's#^\./##' | grep -vxF 'setup.js' | sort -u
  )

  [ -n "$dockerfile_set" ]
  [ -n "$installcore_set" ]
  [ -n "$shipped_set" ]

  if [ "$dockerfile_set" != "$installcore_set" ]; then
    echo "Dockerfile ENV list vs install-core _fox_ext_scripts differ:" >&2
    diff <(echo "$dockerfile_set") <(echo "$installcore_set") >&2 || true
    return 1
  fi
  if [ "$installcore_set" != "$shipped_set" ]; then
    echo "install-core _fox_ext_scripts vs shipped webui_static/*.js (minus setup.js) differ:" >&2
    diff <(echo "$installcore_set") <(echo "$shipped_set") >&2 || true
    return 1
  fi
}
