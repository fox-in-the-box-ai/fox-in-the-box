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
    * ``ImportError`` — by the time this runs the overlay package is already
      imported, so an ImportError from ``register()`` means an agent target was
      renamed/removed upstream (drift), NOT genuine absence. Re-raised as a
      boot-refusing ``RuntimeError``. register()'s import graph is core-upstream
      only (``agent``/``cron``), so this cannot false-fire on a missing optional
      dependency. Genuine "overlay not installed" is caught one level up, at the
      gateway shim's ``from fox_overlay.agent_plugins import ...``.
    * any other ``Exception`` — an unexpected bootstrap failure. Re-raised as a
      boot-refusing ``RuntimeError`` rather than booting without the patches.

    ``FITB_DISABLE_AGENT_OVERLAY`` (``1``/``true``/``yes``) skips the bootstrap
    so a disabled-overlay build boots vanilla without an image rebuild.

    Note: the Bedrock IMDS gate WRAPS (does not source-substitute) its target,
    so it raises no ``AssertionError`` on upstream drift — its anchor is guarded
    separately by ``aws_bedrock_auth.apply_bedrock_adapter_patches()``'s
    ``instance_metadata`` signature check.
    """
    if os.environ.get(_DISABLE_ENV, "").strip().lower() in ("1", "true", "yes"):
        _log.info("%s set — skipping Fox agent-plugin bootstrap", _DISABLE_ENV)
        return
    try:
        register(None)
        # Success marker: the gateway shim fired register() at real boot. The
        # image-selftest greps the gateway log for this line — a docker-exec
        # import can't observe the gateway's in-process patch state.
        _log.info("fox agent-plugin bootstrap applied")
    except AssertionError as exc:
        raise RuntimeError(
            "fox-overlay agent monkey-patch drift: the overlay no longer matches "
            "the pinned hermes-agent source. Refusing to boot the gateway on "
            "un-patched Hermes — re-anchor the overlay against the pinned agent."
        ) from exc
    except ImportError as exc:
        # Genuine absence is handled at the gateway shim (its outer
        # `except ImportError` around importing this module); if we got here the
        # overlay IS present, so an unimportable agent target is upstream drift.
        raise RuntimeError(
            "fox-overlay agent targets not importable — upstream drift; "
            "refusing to boot un-patched"
        ) from exc
    except Exception as exc:
        raise RuntimeError(
            "fox-overlay agent-plugin bootstrap failed unexpectedly — refusing to "
            "boot the gateway without the Fox monkey-patches"
        ) from exc
