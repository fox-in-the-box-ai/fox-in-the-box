"""Agent-side monkey-patch regression tests.

Refreshed for hermes-agent v2026.9.21 (#849), re-anchored for v0.23.6. The
cron diagnostics patches use the function-WRAP idiom;
``auxiliary_client._resolve_task_provider_model`` stays a text-anchor
substitution, while ``_get_auxiliary_task_config`` became a WRAP at v0.23.6
(upstream relocated it to ``agent.auxiliary_task_config`` and has no native
``auxiliary.default``). This suite verifies, after ``register()`` runs:

* text-anchor patches (substitute_function) carry their sentinel on the
  recompiled FUNCTION object, and their target is still defined exactly
  once in upstream (an ``ast`` guard against upstream rename/duplication —
  which is what silently breaks a text anchor);
* wrap patches carry their sentinel on the MODULE;
* the ``_format_job`` wrap actually reaches the tool-API surface
  (``tools.cronjob_tools``), which re-imports ``_format_job`` by value at
  its own module load — the regression guard against a silently-inert wrap;
* the failure-history redaction chokepoint and the FAILED-doc diagnostics
  block behave as specified.

Requires hermes-agent installed (so upstream modules are importable). The
container CI/QA smoke environment satisfies this; a local dev venv usually
does not — those runs skip via ``pytest.importorskip``.

Anti-regression Rule 3: this file is the agent-side regression seed.
"""

import ast
import inspect

import pytest

# Skip the whole module if hermes-agent isn't installed (local dev without
# the full stack). Container CI/QA invokes this with hermes-agent present.
pytest.importorskip("agent.auxiliary_client")
pytest.importorskip("agent.auxiliary_task_config")
pytest.importorskip("cron.jobs")
pytest.importorskip("cron.scheduler")
# Relocated upstream at v0.23.6: tools/cronjob_job_args -> cron/job_args.
pytest.importorskip("cron.job_args")
# Imported BEFORE register() runs (below): cronjob_tools re-imports _format_job
# by value at load, so this ordering is exactly what would expose a
# silently-inert definition-module-only wrap.
pytest.importorskip("tools.cronjob_tools")

from agent import auxiliary_client, auxiliary_task_config  # noqa: E402
from cron import job_args as cron_job_args  # noqa: E402
from cron import jobs, scheduler  # noqa: E402
from tools import cronjob_tools  # noqa: E402

from fox_overlay.agent_plugins import register  # noqa: E402


# substitute_function (text-anchor) patches — sentinel on the FUNCTION object.
FUNCTION_SENTINELS = [
    (
        auxiliary_client,
        "_resolve_task_provider_model",
        "_fox_patched_provider_auto_fallback",
    ),
    (scheduler, "run_job", "_fox_patched_run_job_diagnostics"),
]

# WRAP patches — sentinel on the MODULE. _get_auxiliary_task_config became a
# wrap at v0.23.6 (recomposed from a text splice when upstream relocated it to
# agent.auxiliary_task_config); its sentinel lands on the module, like cron's.
MODULE_SENTINELS = [
    (auxiliary_task_config, "_fox_patched_auxiliary_default_fallback"),
    (jobs, "_fox_patched_record_run_outcome_history"),
    (cron_job_args, "_fox_patched_format_job_failure_history"),
]

# Text-anchor targets that must stay defined exactly once at module scope
# (a rename or duplicate upstream silently breaks a text anchor). The aux.default
# wrap is NOT here — a wrap depends on the symbol, not its source text.
AST_EXACTLY_ONCE = [
    (auxiliary_client, "_resolve_task_provider_model"),
]


@pytest.fixture(scope="module", autouse=True)
def _apply_patches():
    """Invoke fox-overlay register() once for the whole module run."""
    register(None)


@pytest.mark.parametrize(
    "module, function_name, sentinel",
    FUNCTION_SENTINELS,
    ids=[f"{m.__name__}.{fn}" for m, fn, _ in FUNCTION_SENTINELS],
)
def test_function_sentinel_set(module, function_name, sentinel):
    """Each text-anchor patch sets its sentinel on the recompiled function."""
    fn = getattr(module, function_name)
    assert getattr(fn, sentinel, False) is True, (
        f"{module.__name__}.{function_name} missing {sentinel} — patch did not "
        "apply (anchor may have drifted in upstream)"
    )


@pytest.mark.parametrize(
    "module, sentinel",
    MODULE_SENTINELS,
    ids=[f"{m.__name__}:{s}" for m, s in MODULE_SENTINELS],
)
def test_module_sentinel_set(module, sentinel):
    """Each wrap patch sets its sentinel on the live module."""
    assert getattr(module, sentinel, False) is True, (
        f"{module.__name__} missing {sentinel} — wrap did not apply"
    )


@pytest.mark.parametrize(
    "module, function_name",
    AST_EXACTLY_ONCE,
    ids=[f"{m.__name__}.{fn}" for m, fn in AST_EXACTLY_ONCE],
)
def test_text_anchor_target_defined_exactly_once(module, function_name):
    """The substitute_function targets must be defined exactly once at module
    scope; a rename or duplicate upstream is what silently breaks a text
    anchor, so guard it explicitly rather than only via apply()."""
    tree = ast.parse(inspect.getsource(module))
    count = sum(
        1
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == function_name
    )
    assert count == 1, (
        f"{module.__name__}.{function_name} defined {count}x at module scope "
        "(expected exactly 1)"
    )


def test_format_job_wrap_reaches_tool_api_surface():
    """The tool-API path resolves ``_format_job`` through ``cronjob_tools``'s
    own module-global binding, which was imported by value before register()
    ran. The wrap must reach THAT binding or the failure fields are silently
    inert on the surface users actually hit. This is the #849 regression guard.
    """
    assert cronjob_tools._format_job is cron_job_args._format_job
    assert (
        getattr(
            cronjob_tools._format_job, "_fox_patched_format_job_failure_history", False
        )
        is True
    )


def test_record_run_outcome_history_and_redaction():
    """Failures accrue a redacted, capped-at-5 history; success clears it and
    the native failure_streak stays authoritative."""
    secret = "SuperSecretPW123"
    job = {"id": "t", "failure_streak": 0}
    jobs._record_run_outcome(
        job,
        success=False,
        error=f"boom https://u:{secret}@h/x",
        delivery_error=None,
        status=None,
        now="n0",
    )
    assert job["failure_streak"] == 1  # upstream native streak preserved
    assert len(job["fox_failure_history"]) == 1
    assert set(job["fox_failure_history"][0]) == {"at", "error"}
    # The single redaction chokepoint: raw secret never reaches the history.
    assert secret not in job["fox_failure_history"][0]["error"]

    for i in range(6):
        jobs._record_run_outcome(
            job,
            success=False,
            error=f"e{i}",
            delivery_error=None,
            status=None,
            now=f"n{i}",
        )
    assert len(job["fox_failure_history"]) == 5  # capped at last 5
    assert job["fox_failure_history"][-1]["error"] == "e5"

    jobs._record_run_outcome(
        job,
        success=True,
        error=None,
        delivery_error=None,
        status=None,
        now="ok",
    )
    assert job["fox_failure_history"] == []  # mirrors native streak reset
    assert job["failure_streak"] == 0


def test_record_run_outcome_forwards_silent_kwarg():
    """#1040: hermes-agent v1.1.1 added a keyword-only ``silent`` to
    ``_record_run_outcome`` that the core ``mark_job_run`` path forwards on
    EVERY completion (``_record_run_outcome(..., silent=silent)``). The wrap
    must accept AND forward it — a 6-arg wrapper raises ``TypeError`` on every
    cron run. This is a LATENT break: the wrap applies clean at boot (no
    signature check), so the crash only strikes when a job actually runs.
    """
    job = {"id": "s", "failure_streak": 0}
    # Must not raise TypeError on the keyword-only param (the break this guards).
    jobs._record_run_outcome(job, False, "boom", None, None, "n0", silent=True)
    assert job["failure_streak"] == 1  # upstream body ran (call forwarded)
    assert job.get("last_run_silent") is True  # silent actually reached upstream
    assert len(job["fox_failure_history"]) == 1  # Fox history still accrues
    # silent is orthogonal to success: a silent success still clears history.
    jobs._record_run_outcome(job, True, None, None, None, "ok", silent=True)
    assert job["fox_failure_history"] == []
    assert job["failure_streak"] == 0


def test_format_job_surfaces_fields_only_on_failure():
    """Healthy jobs stay clean; failing jobs surface failure_history +
    consecutive_failures. Upstream's redacted last_error is not overwritten."""
    healthy = cronjob_tools._format_job({"id": "j", "prompt": "p"})
    assert "failure_history" not in healthy
    assert "consecutive_failures" not in healthy

    failing = cronjob_tools._format_job(
        {
            "id": "j",
            "prompt": "p",
            "last_status": "error",
            "failure_streak": 2,
            "fox_failure_history": [{"at": "t", "error": "x"}],
        }
    )
    assert failing["failure_history"] == [{"at": "t", "error": "x"}]
    assert failing["consecutive_failures"] == 2


def test_cron_diag_block_has_diagnostics_but_no_traceback():
    """The FAILED-doc block adds agent diagnostics + a session-log pointer and
    deliberately emits NO traceback (upstream format_run_error already does,
    redacted)."""
    from fox_overlay.agent_plugins.fox_overlay_plugin.monkey_patches import (
        cron_diagnostics as cd,
    )

    class _Agent:
        def get_activity_summary(self):
            return {
                "api_call_count": 5,
                "max_iterations": 20,
                "last_activity_desc": "calling tool",
                "seconds_since_activity": 12.4,
                "current_tool": "web_search",
            }

    block = cd._fox_cron_diag_block(_Agent(), "cron_j1_20260922")
    assert "## Agent Diagnostics" in block
    assert (
        "**Session log:** `~/.hermes/sessions/session_cron_j1_20260922.json`" in block
    )
    assert "**Iterations:** 5/20" in block
    assert "**Stuck on tool:** `web_search`" in block
    assert "## Traceback" not in block
    assert "Traceback (most recent call last)" not in block

    # Tolerates a missing agent (e.g. failure before the agent was constructed).
    none_block = cd._fox_cron_diag_block(None, "sid")
    assert "## Agent Diagnostics" in none_block
    assert "**Session log:** `~/.hermes/sessions/session_sid.json`" in none_block


# ── aux.default recompose (v0.23.6 wrap) — route-coupling regression ──────────
# These exercise the wrapped agent.auxiliary_task_config._get_auxiliary_task_config
# through a session-scoped config (no disk), so they resolve the WRAPPER installed
# by register() (accessed via the module attribute at call time).


def test_auxiliary_default_route_split_no_cross_vendor_leak():
    """A global auxiliary.default full route (vendor A) must NOT leak its
    provider/base_url when a task pins ONLY a credential key (vendor B). Route
    keys travel as one unit: pinning any _AUX_ROUTE_KEYS member drops the
    default's whole route group (broadened _fox_route_pinned, CI r1)."""
    aux = {
        "default": {
            "provider": "vendorA",
            "base_url": "https://a.example/v1",
            "api_key": "KEY_A",
            "timeout": 42,  # non-route: still inherited
        },
        "titles": {"api_key": "KEY_B"},  # pins ONLY a credential (vendor B)
    }
    with auxiliary_task_config.session_auxiliary_scope(aux):
        cfg = auxiliary_task_config._get_auxiliary_task_config("titles")
    assert cfg.get("api_key") == "KEY_B"  # task's own credential wins
    assert "provider" not in cfg  # vendor-A route fully dropped
    assert "base_url" not in cfg
    assert cfg.get("timeout") == 42  # non-route default still layers under


def test_auxiliary_default_fills_route_when_task_pins_none():
    """When a task pins NO route key, the default's full route layers under it;
    the task's own non-route values still win."""
    aux = {
        "default": {"provider": "vendorA", "model": "m-a", "timeout": 7},
        "titles": {"timeout": 99},  # non-route only → not route-pinned
    }
    with auxiliary_task_config.session_auxiliary_scope(aux):
        cfg = auxiliary_task_config._get_auxiliary_task_config("titles")
    assert cfg.get("provider") == "vendorA"
    assert cfg.get("model") == "m-a"
    assert cfg.get("timeout") == 99


def test_resolve_task_provider_model_layers_auxiliary_default_model():
    """#242 / #1040 item C: when a task has provider=auto/unset and an explicit
    model that comes ONLY from ``auxiliary.default.model`` (no base_url/api_key),
    the ``_resolve_task_provider_model`` splice must resolve the provider
    EXPLICITLY (via ``_read_main_provider``) so the default model hint wins —
    rather than returning bare ``"auto"``, which ``_resolve_auto`` ignores,
    always falling back to the main model.

    At v1.1.1 upstream added several pre-anchor return branches to this
    function; they are all gated on base_url/api_key, so this model-only case
    still reaches Fox's branch. This test fails if a future upstream refactor
    ever intercepts the case before the Fox splice (the exact silent semantic
    drift the spike flagged as the item-C risk).
    """
    resolve = auxiliary_client._resolve_task_provider_model
    # The splice is recompiled with a SNAPSHOT of the module globals
    # (_substitute.py: ``exec(code, dict(module.__dict__))``), so patch the name
    # on the recompiled function's own ``__globals__`` — that is the dict it
    # actually resolves ``_read_main_provider`` against. ``_read_main_provider``
    # is a functools.partial over config and returns "" with no config on disk.
    sentinel = object()
    orig = resolve.__globals__.get("_read_main_provider", sentinel)
    resolve.__globals__["_read_main_provider"] = lambda: "anthropic"
    try:
        model_id = "us.anthropic.claude-haiku-4-5-20251001-v1:0"
        aux = {"default": {"model": model_id}}  # no provider/base_url/api_key
        with auxiliary_task_config.session_auxiliary_scope(aux):
            provider, model, base_url, api_key, _mode = resolve(task="titles")
    finally:
        if orig is sentinel:
            del resolve.__globals__["_read_main_provider"]
        else:
            resolve.__globals__["_read_main_provider"] = orig
    assert model == model_id  # auxiliary.default.model layered in and survived
    assert provider == "anthropic"  # splice resolved explicitly, NOT bare "auto"
    assert base_url is None and api_key is None


def test_register_is_idempotent():
    """Repeat register() calls are safe — sentinels short-circuit each apply()."""
    register(None)
    register(None)
    for module, function_name, sentinel in FUNCTION_SENTINELS:
        assert getattr(getattr(module, function_name), sentinel, False) is True
    for module, sentinel in MODULE_SENTINELS:
        assert getattr(module, sentinel, False) is True
