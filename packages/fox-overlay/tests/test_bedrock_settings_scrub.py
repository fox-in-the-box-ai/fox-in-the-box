"""Security regression: Bedrock credentials must land in the probe-subprocess scrub.

Patch 010 writes Bedrock credentials under EXACTLY the canonical AWS names
(AWS_ACCESS_KEY_ID / AWS_SECRET_ACCESS_KEY / AWS_SESSION_TOKEN /
AWS_BEARER_TOKEN_BEDROCK). Upstream ``_write_env_file`` mirrors every provider
key into ``os.environ``, so those names DO live in the process environment —
the safety guarantee is NOT "kept out of os.environ". The real guarantee is that
upstream's account-usage probe STRIPS those exact names from the child
subprocess environment when a readonly/background scope sets
``block_process_env_fallback`` (#3961), so a probe cannot authenticate off
ambient instance-role / container AWS credentials. If a future upstream bump
drops a name from that scrub enumeration, Fox's Bedrock credentials would start
leaking into probes. These tests fail loud if either half of the contract
regresses — the membership half and the end-to-end strip half.

The real enumeration lives in ``api.profiles`` (ruamel-backed), which the webui
runtime and the in-container image self-test import for real; a bare
``cd packages/fox-overlay && pytest`` without the webui deps installed skips
honestly rather than asserting against a stub. CI installs the deps
(validate-overlay.yml) so both tests run there.
"""

from __future__ import annotations

import sys
from pathlib import Path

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

_SKIP_REASON = "webui api.profiles (ruamel) not importable in this environment"


def test_profiles_scrub_set_contains_canonical_aws_names():
    """Every canonical AWS name must be a MEMBER of the real returned scrub set,
    not merely mentioned in a comment (AWS_BEARER_TOKEN_BEDROCK appears in a
    profiles.py comment too — a source grep would pass on that alone)."""
    profiles = pytest.importorskip("api.profiles", reason=_SKIP_REASON)
    scrub = set(profiles._profile_secret_env_names(Path("/nonexistent-home")))
    for name in _CANONICAL_AWS_NAMES:
        assert name in scrub, (
            f"{name} is not a member of api.profiles._profile_secret_env_names() — "
            "Bedrock credentials written under this name would not be scrubbed from "
            "the account-usage probe subprocess."
        )


def test_canonical_aws_names_scrubbed_from_probe_subprocess(monkeypatch, tmp_path):
    """End-to-end against the REAL _account_usage_subprocess_env + the REAL
    _profile_secret_env_names enumeration (no stub)."""
    profiles = pytest.importorskip("api.profiles", reason=_SKIP_REASON)
    assert profiles is not None  # the probe path imports it internally
    providers = pytest.importorskip("api.providers", reason=_SKIP_REASON)
    config = pytest.importorskip("api.config", reason=_SKIP_REASON)

    # Ambient AWS credentials in the WebUI process environment — the exact leak
    # vector the scrub exists to close.
    for name in _CANONICAL_AWS_NAMES:
        monkeypatch.setenv(name, f"ambient-{name}")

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
