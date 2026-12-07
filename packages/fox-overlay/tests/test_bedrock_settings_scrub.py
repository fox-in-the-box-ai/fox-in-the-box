"""Security regression: Bedrock credentials must land in the probe-subprocess scrub.

Patch 010 writes Bedrock credentials under EXACTLY the canonical AWS names
(AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY / AWS_SESSION_TOKEN /
AWS_BEARER_TOKEN_BEDROCK) into the profile ``.env`` only, never ``os.environ``.
That choice is only safe because upstream's account-usage probe scrubs those
exact names from the child subprocess environment when a readonly/background
scope sets ``block_process_env_fallback`` (#3961). If a future upstream bump
drops a name from the scrub enumeration, ambient instance-role / container AWS
credentials could silently authenticate a Bedrock probe. These tests fail loud
if either half of that contract regresses.

The fox-overlay unit env runs against the *unpatched* submodule and lacks the
webui's ``ruamel`` dependency, so ``api.profiles`` is not importable here. We
therefore (a) exercise the real ``_account_usage_subprocess_env`` scrub logic
with a minimal ``api.profiles`` stand-in that enumerates the four names, and
(b) assert the real upstream ``api/profiles.py`` source still enumerates them.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_WEBUI = _REPO_ROOT / "forks" / "hermes-webui"
if str(_WEBUI) not in sys.path:
    sys.path.insert(0, str(_WEBUI))

# The four canonical names patch 010 writes Bedrock credentials under.
_CANONICAL_AWS_NAMES = (
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_BEARER_TOKEN_BEDROCK",
)


def _install_profiles_stub(monkeypatch, names):
    """Stand in for the ruamel-dependent api.profiles with just the two symbols
    _account_usage_subprocess_env resolves from it."""
    stub = ModuleType("api.profiles")
    stub._profile_secret_env_names = lambda home: set(names)
    stub.get_active_hermes_home = lambda: Path("/nonexistent-home")
    monkeypatch.setitem(sys.modules, "api.profiles", stub)


def test_canonical_aws_names_scrubbed_from_probe_subprocess(monkeypatch, tmp_path):
    providers = pytest.importorskip(
        "api.providers",
        reason="webui api.providers not importable in this environment",
    )
    config = pytest.importorskip("api.config")

    # Ambient AWS credentials in the WebUI process environment — the exact
    # leak vector the scrub exists to close.
    for name in _CANONICAL_AWS_NAMES:
        monkeypatch.setenv(name, f"ambient-{name}")

    _install_profiles_stub(monkeypatch, _CANONICAL_AWS_NAMES)

    # Profile .env is absent (tmp_path has none), so nothing is re-injected.
    monkeypatch.setattr(
        config._thread_ctx, "block_process_env_fallback", True, raising=False
    )
    try:
        env = providers._account_usage_subprocess_env(tmp_path, "anthropic", None)
    finally:
        monkeypatch.setattr(
            config._thread_ctx, "block_process_env_fallback", False, raising=False
        )

    for name in _CANONICAL_AWS_NAMES:
        assert name not in env, (
            f"{name} leaked into the account-usage probe subprocess env — "
            "Bedrock credentials written under this name would not be scrubbed."
        )


def test_upstream_profiles_enumerates_canonical_aws_names():
    """The scrub set is only complete if api/profiles.py still enumerates every
    canonical AWS name. Source-level check (api.profiles needs ruamel to import
    in a full env; the enumeration itself is a plain module-level tuple)."""
    source = (_WEBUI / "api" / "profiles.py").read_text(encoding="utf-8")
    for name in _CANONICAL_AWS_NAMES:
        assert f'"{name}"' in source, (
            f"{name} is no longer enumerated in api/profiles.py — the probe scrub "
            "no longer covers a name patch 010 writes Bedrock credentials under."
        )
