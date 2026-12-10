"""Fox overlay entry-point for hermes-agent's plugin manager.

``fox_overlay`` is wired in ``packages/fox-overlay/pyproject.toml`` under
the ``[project.entry-points."hermes_agent.plugins"]`` group.

``register(ctx)`` is called once per process by:

* hermes-agent's ``PluginManager.discover_and_load`` (only from ``hermes``
  CLI subcommands), AND
* the Fox bootstrap shim added to ``forks/hermes-agent/gateway/run.py`` for
  the gateway code path (upstream's gateway never calls PluginManager
  directly; the shim is a Phase-3 follow-on patch — see fork PR #2).

We apply the agent-side monkey-patches here so the patched behavior is
in place before any runtime code path touches the patched symbols.

Note on mem0_oss: the original Phase 3 plan relocated mem0_oss to this
overlay as a second entry-point plugin. During Phase 3b PR review,
Engineer discovered upstream's memory-provider discovery is a separate
system (``plugins/memory/__init__.py``) with its own ``FakePluginContext``
exposing ``register_memory_provider`` (which standard ``PluginContext``
lacks). The relocation was reverted (fork PR #3 + companion monorepo
changes); mem0_oss remains a bundled fork plugin until a dedicated
future phase properly relocates memory providers.

Phase 3 of the v0.6.0 upstream-separation migration (fox-in-the-box-ai/
fox-in-the-box#155).
"""

import logging
import os

from .fox_overlay_plugin.monkey_patches import (
    auxiliary_client,
    bedrock_imds,
    cron_diagnostics,
)

_log = logging.getLogger("fox_overlay.agent_plugins")

_DISABLE_ENV = "FITB_DISABLE_AGENT_OVERLAY"

# runtime_provider target_model patch REMOVED 2026-08-17: upstream
# v2026.8.16.2 ships the fix natively (runtime_provider.py:2211 uses
# target_model in the Bedrock api_mode read) — the Phase 0 PR-campaign
# outcome this patch's docstring planned for.


def register(ctx) -> None:
    """Entry point. ``ctx`` is a ``PluginContext`` from ``hermes_cli.plugins``.

    Idempotent: each ``apply()`` no-ops on its second call via per-target
    sentinel attribute.
    """
    auxiliary_client.apply()
    cron_diagnostics.apply()
    bedrock_imds.apply()


def bootstrap_for_gateway() -> None:
    """Fire the Fox agent monkey-patches from the gateway startup path.

    The gateway never invokes hermes-agent's ``PluginManager`` (that runs
    only from ``hermes`` CLI subcommands), so the static gateway shim in
    ``gateway/run_startup.py`` calls this single entry to apply ``register()``
    at gateway boot.

    Fail-loud policy (§19.4 invariant 3 — no silent degradation): overlay
    drift must never degrade into a quiet vanilla boot.

    * ``AssertionError`` — a ``_substitute.py`` anchor/signature mismatch: the
      overlay no longer matches the pinned hermes-agent source. Re-raised as a
      boot-refusing ``RuntimeError`` so the container fails at boot instead of
      serving un-patched Hermes.
    * ``ImportError`` — the overlay's agent targets are genuinely absent (the
      additive/removable invariant, §19.4 #2: a build with the overlay stripped
      must still boot vanilla). Logged and swallowed.
    * any other ``Exception`` — an unexpected bootstrap failure. Re-raised as a
      boot-refusing ``RuntimeError`` rather than booting without the patches.

    ``FITB_DISABLE_AGENT_OVERLAY`` (``1``/``true``/``yes``) skips the bootstrap
    so a disabled-overlay build boots vanilla without an image rebuild.

    Note: the Bedrock IMDS gate WRAPS (does not source-substitute) its target,
    so it raises no ``AssertionError`` on upstream drift — its anchor is guarded
    separately by ``aws_bedrock_auth.apply_bedrock_adapter_patches()``'s
    ``instance_metadata`` signature assertion.
    """
    if os.environ.get(_DISABLE_ENV, "").strip().lower() in ("1", "true", "yes"):
        _log.info("%s set — skipping Fox agent-plugin bootstrap", _DISABLE_ENV)
        return
    try:
        register(None)
    except AssertionError as exc:
        raise RuntimeError(
            "fox-overlay agent monkey-patch drift: the overlay no longer matches "
            "the pinned hermes-agent source. Refusing to boot the gateway on "
            "un-patched Hermes — re-anchor the overlay against the pinned agent."
        ) from exc
    except ImportError:
        _log.debug(
            "fox-overlay agent targets not importable — booting without Fox agent patches"
        )
    except Exception as exc:
        raise RuntimeError(
            "fox-overlay agent-plugin bootstrap failed unexpectedly — refusing to "
            "boot the gateway without the Fox monkey-patches"
        ) from exc
