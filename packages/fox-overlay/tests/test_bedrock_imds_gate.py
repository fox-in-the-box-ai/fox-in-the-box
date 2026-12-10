"""Unit tests for fox_overlay.aws_bedrock_auth IMDS gate.

Re-anchored for agent v0.23.6 (CI r1): upstream's ``resolve_aws_auth_env_var`` /
``has_aws_credentials`` gained a native ``instance_metadata`` keyword, and the
Fox gate now FORWARDS ``instance_metadata=False`` (unless
``HERMES_BEDROCK_ALLOW_INSTANCE_ROLE`` is set) instead of probing
``credentials.method``. These tests drive a fake ``agent.bedrock_adapter`` that
mirrors that native semantics — no real agent needed.
"""

from __future__ import annotations

import sys
from types import ModuleType

import pytest

from fox_overlay import aws_bedrock_auth as gate


@pytest.fixture(autouse=True)
def _reset_sentinels():
    """Defensively clear the adapter sentinel off any REAL agent.bedrock_adapter
    (the fakes installed below are reverted by monkeypatch.setitem)."""
    yield
    mod = sys.modules.get("agent.bedrock_adapter")
    if mod is not None and hasattr(mod, gate._ADAPTER_SENTINEL):
        try:
            delattr(mod, gate._ADAPTER_SENTINEL)
        except Exception:
            pass


def test_instance_role_allowed_default_false(monkeypatch):
    monkeypatch.delenv(gate._ALLOW_ENV, raising=False)
    assert gate.instance_role_allowed({}) is False
    assert gate.instance_role_allowed({gate._ALLOW_ENV: "0"}) is False


def test_instance_role_allowed_opt_in():
    assert gate.instance_role_allowed({gate._ALLOW_ENV: "1"}) is True
    assert gate.instance_role_allowed({gate._ALLOW_ENV: "true"}) is True
    assert gate.instance_role_allowed({gate._ALLOW_ENV: "YES"}) is True


def _imds_only(env, instance_metadata):
    """UNGATED upstream: an instance role resolves ONLY through the IMDS leg."""
    return "iam-role" if instance_metadata else None


def _env_source(env, instance_metadata):
    """UNGATED upstream: an explicit env-var / shared-credentials source resolves
    regardless of the IMDS leg."""
    return "AWS_PROFILE"


def _install_fake_bedrock_adapter(monkeypatch, *, resolver):
    """Install a minimal agent.bedrock_adapter stand-in mirroring upstream's
    native ``instance_metadata`` semantics, then apply the gate.

    ``resolver(env, instance_metadata) -> source|None`` is the UNGATED upstream
    behavior. ``calls`` records the ``instance_metadata`` the gate forwarded, so
    a test can assert the IMDS leg was gated off/on.
    """
    calls = []

    def resolve_aws_auth_env_var(env=None, *, instance_metadata=True):
        calls.append(instance_metadata)
        return resolver(env or {}, instance_metadata)

    def has_aws_credentials(env=None, *, instance_metadata=True):
        return (
            resolve_aws_auth_env_var(env, instance_metadata=instance_metadata)
            is not None
        )

    adapter = ModuleType("agent.bedrock_adapter")
    adapter.resolve_aws_auth_env_var = resolve_aws_auth_env_var
    adapter.has_aws_credentials = has_aws_credentials

    agent_pkg = ModuleType("agent")
    agent_pkg.bedrock_adapter = adapter
    monkeypatch.setitem(sys.modules, "agent", agent_pkg)
    monkeypatch.setitem(sys.modules, "agent.bedrock_adapter", adapter)

    gate.apply_bedrock_adapter_patches()
    return adapter, calls


def test_imds_iam_role_gated_by_default(monkeypatch):
    adapter, calls = _install_fake_bedrock_adapter(monkeypatch, resolver=_imds_only)
    monkeypatch.delenv(gate._ALLOW_ENV, raising=False)

    assert adapter.resolve_aws_auth_env_var({}) is None
    assert adapter.has_aws_credentials({}) is False
    # The gate forwarded instance_metadata=False — the IMDS leg is disabled.
    assert calls and all(im is False for im in calls)


def test_imds_iam_role_allowed_with_opt_in(monkeypatch):
    adapter, calls = _install_fake_bedrock_adapter(monkeypatch, resolver=_imds_only)

    assert adapter.resolve_aws_auth_env_var({gate._ALLOW_ENV: "1"}) == "iam-role"
    assert adapter.has_aws_credentials({gate._ALLOW_ENV: "1"}) is True
    # Opt-in → the gate forwarded instance_metadata=True.
    assert calls and all(im is True for im in calls)


def test_explicit_env_source_unaffected_even_with_imds_gated(monkeypatch):
    # shared-credentials-file / AWS_PROFILE etc. resolve without the IMDS leg, so
    # they still count even though the gate forced instance_metadata=False.
    adapter, _calls = _install_fake_bedrock_adapter(monkeypatch, resolver=_env_source)
    monkeypatch.delenv(gate._ALLOW_ENV, raising=False)

    assert adapter.resolve_aws_auth_env_var({"AWS_PROFILE": "prod"}) == "AWS_PROFILE"
    assert adapter.has_aws_credentials({"AWS_PROFILE": "prod"}) is True


def test_caller_instance_metadata_false_is_honored_over_opt_in(monkeypatch):
    # Opt-in is set, but a caller that explicitly passes instance_metadata=False
    # keeps that narrower intent — the gate only ever REMOVES the IMDS leg.
    adapter, calls = _install_fake_bedrock_adapter(monkeypatch, resolver=_imds_only)

    assert (
        adapter.resolve_aws_auth_env_var(
            {gate._ALLOW_ENV: "1"}, instance_metadata=False
        )
        is None
    )
    assert calls == [False]


def test_resolver_without_instance_metadata_kwarg_refuses_patch(monkeypatch):
    """#1045(C): the gate disables boto3's EC2 IMDS leg by FORWARDING
    ``instance_metadata=False``. The Bedrock patch wraps (does not source-
    substitute), so a future hermes-agent bump that drops that native keyword
    raises no AssertionError on its own — the gate would silently fail OPEN.
    ``apply_bedrock_adapter_patches`` must fail loud instead."""

    def resolve_aws_auth_env_var(env=None):  # NOTE: no instance_metadata kwarg
        return "iam-role"

    def has_aws_credentials(env=None):
        return True

    adapter = ModuleType("agent.bedrock_adapter")
    adapter.resolve_aws_auth_env_var = resolve_aws_auth_env_var
    adapter.has_aws_credentials = has_aws_credentials

    agent_pkg = ModuleType("agent")
    agent_pkg.bedrock_adapter = adapter
    monkeypatch.setitem(sys.modules, "agent", agent_pkg)
    monkeypatch.setitem(sys.modules, "agent.bedrock_adapter", adapter)

    # Explicit raise (not `assert`) so the guard survives `python -O`.
    with pytest.raises(RuntimeError, match="instance_metadata"):
        gate.apply_bedrock_adapter_patches()


def test_normalize_bedrock_provider_strips_oauth():
    from fox_overlay.webui_patches.providers import _normalize_bedrock_provider

    entry = {
        "id": "bedrock",
        "has_key": True,
        "is_oauth": True,
        "key_source": "oauth",
    }
    _normalize_bedrock_provider(entry)
    assert entry["is_oauth"] is False
    assert entry["key_source"] == "config_yaml"


def test_normalize_ignores_other_providers():
    from fox_overlay.webui_patches.providers import _normalize_bedrock_provider

    entry = {
        "id": "anthropic",
        "has_key": True,
        "is_oauth": True,
        "key_source": "oauth",
    }
    _normalize_bedrock_provider(entry)
    assert entry["is_oauth"] is True
    assert entry["key_source"] == "oauth"
