"""Unit tests for fox_overlay.agent_plugins.bootstrap_for_gateway (#1045).

The gateway shim calls bootstrap_for_gateway() to fire the Fox agent
monkey-patches at gateway boot. Its fail-loud contract (§19.4 invariant 3):

* AssertionError (a _substitute.py anchor/signature drift) → boot-refusing
  RuntimeError, never a silent vanilla boot.
* ImportError from register() (an agent target renamed/removed upstream — drift,
  since the overlay is present by the time bootstrap runs) → boot-refusing
  RuntimeError. Genuine "overlay not installed" is handled one level up, at the
  gateway shim, so it is not modelled here.
* any other Exception → boot-refusing RuntimeError.
* FITB_DISABLE_AGENT_OVERLAY=1 → skip register() entirely.

Importing fox_overlay.agent_plugins pulls the agent/cron monkey-patch modules,
which `from agent import ...` / `from cron import ...` at module load. hermes-
agent is not installed in a dev venv, so install lightweight stubs (the same
approach test_boot_invariant.py uses for api.auth) and monkeypatch register()
— the real apply() path is never exercised here, only the exception policy.
"""

import sys
from types import ModuleType

import pytest


def _purge_agent_plugins():
    for name in list(sys.modules):
        if name == "fox_overlay.agent_plugins" or name.startswith(
            "fox_overlay.agent_plugins."
        ):
            del sys.modules[name]


@pytest.fixture
def agent_plugins(monkeypatch):
    """Import fox_overlay.agent_plugins against stubbed upstream modules.

    Stubs are installed via monkeypatch.setitem (auto-restored), and the
    agent_plugins module tree is purged before AND after so the import binds to
    the stubs here and later tests re-import against the real environment — no
    order dependence, safe in parallel.
    """
    agent_pkg = ModuleType("agent")
    agent_pkg.auxiliary_client = ModuleType("agent.auxiliary_client")
    agent_pkg.auxiliary_task_config = ModuleType("agent.auxiliary_task_config")
    agent_pkg.redact = ModuleType("agent.redact")
    agent_pkg.redact.redact_sensitive_text = lambda text, *a, **k: text

    cron_pkg = ModuleType("cron")
    cron_pkg.job_args = ModuleType("cron.job_args")
    cron_pkg.jobs = ModuleType("cron.jobs")
    cron_pkg.scheduler = ModuleType("cron.scheduler")

    stubs = {
        "agent": agent_pkg,
        "agent.auxiliary_client": agent_pkg.auxiliary_client,
        "agent.auxiliary_task_config": agent_pkg.auxiliary_task_config,
        "agent.redact": agent_pkg.redact,
        "cron": cron_pkg,
        "cron.job_args": cron_pkg.job_args,
        "cron.jobs": cron_pkg.jobs,
        "cron.scheduler": cron_pkg.scheduler,
    }
    for name, mod in stubs.items():
        monkeypatch.setitem(sys.modules, name, mod)

    _purge_agent_plugins()
    import fox_overlay.agent_plugins as ap

    yield ap
    _purge_agent_plugins()


def test_disabled_env_skips_register(agent_plugins, monkeypatch):
    """FITB_DISABLE_AGENT_OVERLAY=1 → register() is never called."""
    called = []
    monkeypatch.setattr(agent_plugins, "register", lambda ctx: called.append(ctx))
    monkeypatch.setenv("FITB_DISABLE_AGENT_OVERLAY", "1")

    agent_plugins.bootstrap_for_gateway()

    assert called == []


def test_happy_path_calls_register_once(agent_plugins, monkeypatch):
    """Overlay enabled → register(None) is invoked exactly once."""
    called = []
    monkeypatch.setattr(agent_plugins, "register", lambda ctx: called.append(ctx))
    monkeypatch.delenv("FITB_DISABLE_AGENT_OVERLAY", raising=False)

    agent_plugins.bootstrap_for_gateway()

    assert called == [None]


def test_assertion_error_refuses_boot(agent_plugins, monkeypatch):
    """A _substitute.py drift (AssertionError) → boot-refusing RuntimeError."""

    def _drift(ctx):
        raise AssertionError("anchor drift")

    monkeypatch.setattr(agent_plugins, "register", _drift)
    monkeypatch.delenv("FITB_DISABLE_AGENT_OVERLAY", raising=False)

    with pytest.raises(RuntimeError) as exc_info:
        agent_plugins.bootstrap_for_gateway()

    # The original AssertionError is preserved as the cause (not swallowed).
    assert isinstance(exc_info.value.__cause__, AssertionError)


def test_import_error_from_register_refuses_boot(agent_plugins, monkeypatch):
    """An ImportError from register() is upstream drift (an agent target was
    renamed/removed) — the overlay is already imported by the time bootstrap
    runs, so this must fail loud, never boot un-patched. Genuine
    "overlay not installed" is caught at the gateway shim, not here."""

    def _missing(ctx):
        raise ImportError("agent target renamed upstream")

    monkeypatch.setattr(agent_plugins, "register", _missing)
    monkeypatch.delenv("FITB_DISABLE_AGENT_OVERLAY", raising=False)

    with pytest.raises(RuntimeError) as exc_info:
        agent_plugins.bootstrap_for_gateway()

    # The original ImportError is preserved as the cause (not swallowed).
    assert isinstance(exc_info.value.__cause__, ImportError)


def test_unexpected_exception_refuses_boot(agent_plugins, monkeypatch):
    """Any other failure → boot-refusing RuntimeError, never a silent boot."""

    def _boom(ctx):
        raise ValueError("unexpected")

    monkeypatch.setattr(agent_plugins, "register", _boom)
    monkeypatch.delenv("FITB_DISABLE_AGENT_OVERLAY", raising=False)

    with pytest.raises(RuntimeError) as exc_info:
        agent_plugins.bootstrap_for_gateway()

    assert isinstance(exc_info.value.__cause__, ValueError)
