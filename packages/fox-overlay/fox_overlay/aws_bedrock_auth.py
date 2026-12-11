"""Fox: gate Bedrock auth on EC2/Lightsail IMDS instance roles.

Upstream Hermes treats any boto3-resolved credential as authenticated
Bedrock (``resolve_aws_auth_env_var`` → ``"iam-role"``). On AWS VMs the
default instance profile is always reachable via IMDS, so Fox/WebUI show
Bedrock as logged in (mislabelled "OAuth") and auto-select it — then
``InvokeModel`` fails with AccessDenied when the role has no Bedrock
rights.

Default Fox behaviour: ignore an EC2/Lightsail IMDS instance role unless
``HERMES_BEDROCK_ALLOW_INSTANCE_ROLE=1`` (or ``true``/``yes``).

Re-anchored for agent v0.23.6: upstream added a native ``instance_metadata``
keyword to ``resolve_aws_auth_env_var`` / ``has_aws_credentials`` /
``_boto3_chain_has_credentials`` — passing ``instance_metadata=False`` makes
boto3 skip the EC2 metadata (169.254.169.254) lookup for that call only.
That is exactly the gate Fox wants, so the overlay now simply FORWARDS
``instance_metadata=False`` by default (unless the opt-in env var is set)
instead of the old post-hoc ``credentials.method`` probe. Explicit env-var
sources (bearer token, access keys, ``AWS_PROFILE``) and non-IMDS boto3
methods (``shared-credentials-file``, ECS/container role, assume-role, IRSA
web identity) still count — boto3 only loses the EC2 instance-profile leg.
One cosmetic consequence: upstream reports every boto3-chain hit as
``"iam-role"`` (it never exposed finer method strings), so ``key_source``
in the auth-status panel is ``"iam-role"`` for those, not the old
finer-grained method name. The security behaviour is unchanged.
"""

from __future__ import annotations

import inspect
import logging
import os
from typing import Any, Dict, Optional

_log = logging.getLogger("fox_overlay.aws_bedrock_auth")

_ADAPTER_SENTINEL = "_fox_patched_bedrock_imds_gate"
_AUTH_STATUS_SENTINEL = "_fox_patched_bedrock_auth_status"
_ALLOW_ENV = "HERMES_BEDROCK_ALLOW_INSTANCE_ROLE"


def instance_role_allowed(env: Optional[Dict[str, str]] = None) -> bool:
    e = env if env is not None else os.environ
    return str(e.get(_ALLOW_ENV, "")).strip().lower() in ("1", "true", "yes")


def apply_bedrock_adapter_patches() -> None:
    """Wrap ``agent.bedrock_adapter`` credential helpers. Idempotent."""
    try:
        from agent import bedrock_adapter as ba
    except ImportError:
        _log.debug("agent.bedrock_adapter not importable; skipping IMDS gate")
        return

    if getattr(ba, _ADAPTER_SENTINEL, False):
        return

    # Fail loud on upstream drift (§19.4 invariant 3): the gate works by
    # FORWARDING instance_metadata=False to turn boto3's EC2 IMDS leg off. If a
    # future hermes-agent bump drops that keyword, the gate would silently fail
    # OPEN — IMDS instance-role creds re-accepted as authenticated Bedrock. The
    # Bedrock patch wraps (does not source-substitute) its target, so no
    # AssertionError would otherwise fire; this signature check is its drift
    # signal, surfacing as a boot-refusing error via bootstrap_for_gateway().
    # `in parameters` also trips if a future upstream collapses the signature to
    # bare **kwargs (instance_metadata stops being a named parameter) — that
    # fails safe (refuses to patch) rather than forwarding into a signature the
    # gate can no longer rely on.
    _resolve_params = inspect.signature(ba.resolve_aws_auth_env_var).parameters
    if "instance_metadata" not in _resolve_params:
        # Explicit raise, NOT `assert`: a security drift-guard must survive
        # `python -O` / PYTHONOPTIMIZE, which strips assert statements.
        raise RuntimeError(
            "agent.bedrock_adapter.resolve_aws_auth_env_var lost its "
            "'instance_metadata' keyword — the Fox IMDS gate can no longer disable "
            "the EC2 metadata leg. Re-anchor the Bedrock overlay against the pinned "
            "hermes-agent."
        )

    _orig_resolve = ba.resolve_aws_auth_env_var

    def resolve_aws_auth_env_var(
        env: Optional[Dict[str, str]] = None,
        *,
        instance_metadata: bool = True,
    ) -> Optional[str]:
        # Force the native IMDS leg OFF unless the opt-in env var is set. A caller
        # that already requested instance_metadata=False keeps that narrower
        # intent: the gate only ever REMOVES the IMDS leg, never adds it back.
        effective = instance_metadata and instance_role_allowed(env)
        return _orig_resolve(env, instance_metadata=effective)

    def has_aws_credentials(
        env: Optional[Dict[str, str]] = None,
        *,
        instance_metadata: bool = True,
    ) -> bool:
        # Route through the gated resolver above rather than upstream's own
        # second boto3 probe — that probe would re-accept IMDS after we gated it.
        return (
            resolve_aws_auth_env_var(env, instance_metadata=instance_metadata)
            is not None
        )

    ba.resolve_aws_auth_env_var = resolve_aws_auth_env_var
    ba.has_aws_credentials = has_aws_credentials
    setattr(ba, _ADAPTER_SENTINEL, True)
    _log.info(
        "[fox-overlay] Bedrock IMDS instance-role gate enabled (opt-in via %s=1)",
        _ALLOW_ENV,
    )


def apply_auth_status_patch() -> None:
    """Enrich aws_sdk ``get_auth_status`` with ``key_source``. Idempotent."""
    try:
        from hermes_cli import auth as auth_mod
    except ImportError:
        _log.debug("hermes_cli.auth not importable; skipping auth_status patch")
        return

    upstream = auth_mod.get_auth_status
    if getattr(upstream, _AUTH_STATUS_SENTINEL, False):
        return

    def get_auth_status(provider_id: Optional[str] = None) -> Dict[str, Any]:
        result = upstream(provider_id)
        if not isinstance(result, dict):
            return result
        try:
            target = str(result.get("provider") or provider_id or "").strip()
            pconfig = auth_mod.PROVIDER_REGISTRY.get(target)
            if not pconfig or getattr(pconfig, "auth_type", None) != "aws_sdk":
                return result
            if not result.get("logged_in"):
                out = dict(result)
                out.setdefault("key_source", "")
                return out
            from agent.bedrock_adapter import resolve_aws_auth_env_var

            out = dict(result)
            out["key_source"] = resolve_aws_auth_env_var() or "aws_sdk"
            return out
        except Exception:
            return result

    setattr(get_auth_status, _AUTH_STATUS_SENTINEL, True)
    get_auth_status.__name__ = upstream.__name__
    get_auth_status.__doc__ = upstream.__doc__
    auth_mod.get_auth_status = get_auth_status
    _log.info(
        "[fox-overlay] hermes_cli.auth.get_auth_status aws_sdk key_source enrich enabled"
    )
