"""Fox patches for auxiliary-task provider/model resolution.

Two patches restoring Fox edits from hermes-agent fork commits
5e0d847cb and 026a12487, re-anchored for agent v0.23.6:

1. ``agent.auxiliary_client._resolve_task_provider_model``: when the
   auxiliary config provider is ``"auto"`` (or unset) but an explicit
   model is specified, resolve the provider explicitly via
   ``_read_main_provider()`` so the model hint actually wins. Without
   this, ``_resolve_auto`` ignores the model hint and always uses the
   main model. The return-tail anchor is byte-identical at v0.23.6
   (``_read_main_provider`` is now a ``functools.partial`` but is still
   import-visible in the module namespace), so this stays a
   ``substitute_function`` text splice.

2. ``_get_auxiliary_task_config``: fall back to ``auxiliary.default``
   when no task-specific config exists. **RECOMPOSED** at v0.23.6 from a
   text splice to a FUNCTION-WRAP. Upstream moved the function out of
   ``auxiliary_client`` into ``agent.auxiliary_task_config`` (and merely
   re-exports it), so the old in-function text anchor no longer exists.
   Upstream has NO native ``auxiliary.default`` — its ``inherit_from`` is
   plugin-slot inheritance declared by a plugin author, not a global
   user-config default — so retiring the patch would REGRESS Fox. The
   wrap calls upstream first and layers ``auxiliary.default`` underneath
   (upstream result wins per key), honouring the new route-coupling
   contract: the route keys (``_AUX_ROUTE_KEYS``) travel as one unit and
   the default's route is applied only when the task owns no route of its
   own, so one vendor's key can never reach another's endpoint
   (#113322 / #130895).

Order matters in :func:`apply`: the wrap (2) is installed BEFORE the
``substitute_function`` splice (1). ``substitute_function`` snapshots the
upstream module's globals when it recompiles; installing the wrap first
means the recompiled ``_resolve_task_provider_model`` sees the wrapped
``_get_auxiliary_task_config`` and ``auxiliary.default`` reaches it.
"""

from agent import auxiliary_client as _u
from agent import auxiliary_task_config as _u_atc

from ._helpers import substitute_function

_RESOLVE_SENTINEL = "_fox_patched_provider_auto_fallback"
_DEFAULT_WRAP_SENTINEL = "_fox_patched_auxiliary_default_fallback"


def _fox_route_pinned(cfg: dict) -> bool:
    """True when the task's own config pins ANY route key, so the global
    default's whole route group (``_AUX_ROUTE_KEYS``) is dropped before layering.

    Broadened at v0.23.6: checking only provider/model/base_url leaked a
    default's provider+base_url when a task pinned ONLY a credential key
    (default = vendor-A full route, task api_key = vendor-B → A's endpoint with
    B's key). Any route key the task owns (api_key/key_env/api_key_env/api_mode/
    reasoning_effort too) counts. Empty-string placeholders do NOT pin — they
    mean "follow the default"; `provider: auto` is such a placeholder. A
    non-string value (e.g. ``reasoning_effort: false``) is an explicit choice."""
    cfg = cfg if isinstance(cfg, dict) else {}
    for key in _u_atc._AUX_ROUTE_KEYS:
        if key not in cfg:
            continue
        val = cfg[key]
        if val is None:
            continue
        if isinstance(val, str):
            s = val.strip()
            if s == "" or (key == "provider" and s.lower() == "auto"):
                continue
            return True
        # A non-string route value is an explicit, non-placeholder choice.
        return True
    return False


def _fox_auxiliary_default() -> dict:
    """Read ``auxiliary.default`` from the active config source.

    Honours a bypass session scope exactly like upstream ``_task_config``: a
    session's own saved ``auxiliary`` (safe mode / ``--ignore-user-config``)
    wins and the profile is NOT read; otherwise ``config.yaml`` via
    ``load_config_readonly``. Returns ``{}`` when unavailable."""
    aux = _u_atc._SESSION_AUXILIARY.get()
    if aux is None:
        try:
            from hermes_cli.config import load_config_readonly

            config = load_config_readonly()
        except ImportError:
            return {}
        aux = config.get("auxiliary", {}) if isinstance(config, dict) else {}
    if not isinstance(aux, dict):
        return {}
    default = aux.get("default", {})
    return default if isinstance(default, dict) else {}


def _apply_auxiliary_default_wrap() -> None:
    """WRAP ``agent.auxiliary_task_config._get_auxiliary_task_config`` to layer
    ``auxiliary.default`` under the resolved task config."""
    if getattr(_u_atc, _DEFAULT_WRAP_SENTINEL, False):
        return

    _orig = _u_atc._get_auxiliary_task_config
    _route_keys = _u_atc._AUX_ROUTE_KEYS

    def _get_auxiliary_task_config(task, _seen=frozenset()):
        result = _orig(task, _seen)
        # Only layer the global default at the TOP-LEVEL resolution. Upstream's
        # inherit_from recursion carries a non-empty ``_seen``; layering there
        # would double-apply the default (upstream has already resolved the base).
        if _seen or not task or not isinstance(result, dict):
            return result
        default = _fox_auxiliary_default()
        if not default:
            return result
        # Route-coupling: drop the default's route group unless the task owns no
        # route of its own. ``route_authoritative`` tasks (one-shot fallbacks that
        # name a complete route) must never inherit a default endpoint/key either.
        if getattr(task, "route_authoritative", False) or _fox_route_pinned(result):
            default = {k: v for k, v in default.items() if k not in _route_keys}
        # Upstream result wins per key; the default fills only the gaps.
        return {**default, **result}

    _get_auxiliary_task_config.__name__ = _orig.__name__
    _get_auxiliary_task_config.__doc__ = _orig.__doc__
    setattr(_get_auxiliary_task_config, _DEFAULT_WRAP_SENTINEL, True)
    # Rebind BOTH bindings (cron-style). ``auxiliary_client`` imported the
    # function by value at module load (``from agent.auxiliary_task_config import
    # _get_auxiliary_task_config``) and every in-module caller resolves THAT
    # module-global, not the definition in ``auxiliary_task_config``. Rebinding
    # only one leaves half the call sites on the unwrapped original — the
    # silent-inert class cron_diagnostics documents at its ``_format_job`` rebind.
    _u_atc._get_auxiliary_task_config = _get_auxiliary_task_config
    _u._get_auxiliary_task_config = _get_auxiliary_task_config
    setattr(_u_atc, _DEFAULT_WRAP_SENTINEL, True)
    setattr(_u, _DEFAULT_WRAP_SENTINEL, True)


def _apply_resolve_task_provider_model_patch() -> None:
    """Insert the explicit-provider branch into ``_resolve_task_provider_model``.

    The return-tail anchor is byte-identical at v0.23.6 (verified against the
    checked-out submodule); ``substitute_function`` fails loudly at apply() if it
    ever drifts, so the splice catches upstream refactors at build, not runtime."""
    substitute_function(
        upstream_module=_u,
        function_name="_resolve_task_provider_model",
        substitutions=[
            (
                '    if cfg_provider and cfg_provider != "auto":\n'
                "        return cfg_provider, resolved_model, cfg_base_url, cfg_api_key, resolved_api_mode\n"
                '    return "auto", resolved_model, None, None, resolved_api_mode\n',
                '    if cfg_provider and cfg_provider != "auto":\n'
                "        return cfg_provider, resolved_model, cfg_base_url, cfg_api_key, resolved_api_mode\n"
                '    # Fox patch (#242): provider is "auto" (or unset) but config specified\n'
                "    # an explicit model (e.g. auxiliary.default.model = us.anthropic.claude-...).\n"
                "    # _resolve_auto ignores the model hint and always uses the main model,\n"
                "    # so we must resolve the provider explicitly here to honour cfg_model.\n"
                "    if resolved_model:\n"
                '        explicit_provider = _read_main_provider() or "auto"\n'
                '        if explicit_provider and explicit_provider != "auto":\n'
                "            return explicit_provider, resolved_model, None, None, resolved_api_mode\n"
                '    return "auto", resolved_model, None, None, resolved_api_mode\n',
            ),
        ],
        sentinel=_RESOLVE_SENTINEL,
    )


def apply() -> None:
    # Wrap FIRST (see module docstring): substitute_function snapshots the
    # module globals, so _resolve_task_provider_model must be recompiled AFTER
    # _get_auxiliary_task_config has been rebound to the wrapper.
    _apply_auxiliary_default_wrap()
    _apply_resolve_task_provider_model_patch()
