"""Fox webui monkey-patches — Phase 6 of v0.6.0 upstream-separation.

Each module here patches mid-file Fox edits into upstream hermes-webui
files (api/streaming.py, api/models.py, api/config.py, api/providers.py,
api/updates.py). Fork-side, those files are restored to virgin upstream
content (Phase 6 per-module fork PRs); the Fox behavior is reinstated
at runtime via these patches.

Each patch module exports an ``apply()`` function that is idempotent —
re-running it is a no-op once the per-target sentinel is set. The
``apply_all()`` function below invokes each module's ``apply()`` in
order; ``fox_overlay.bootstrap.install()`` calls ``apply_all()`` after
``webui_modules`` are imported (so dispatcher entries register first).

Substitution mechanics live in ``_helpers.substitute_function`` —
``inspect.getsource`` + textual anchor substitution. Anchors MUST be
unique within the target function; mismatched anchors fail at boot
with a precise diagnostic so Phase 9 nightly upstream-watch CI catches
upstream drift.
"""
import logging

_log = logging.getLogger("fox_overlay.webui_patches")


def apply_all() -> None:
    """Apply every Fox webui monkey-patch. Called once from bootstrap.install().

    Ordering: config FIRST per issue #190 — Phase 5 webui modules read
    settings whose defaults config.py provides. (For Phase 6 internal
    ordering only — historical providers/models PRs already shipped and
    don't read config keys.)
    """
    from . import config
    config.apply()
    # Note: the v0.6.2 providers env-reload patch was retired (#269). The
    # current providers.py module is a different fix: Bedrock IMDS gate +
    # OAuth mislabel. models.py patch removed Phase 8 #239 — upstream
    # v0.51.84 ships Fox's #1558 P0 guard natively.
    from . import streaming
    streaming.apply()
    from . import auth
    auth.apply()
    # auth_body_drain retired in the v0.52.763 bump: upstream now ships
    # check_auth_or_close (api/auth.py), which arms close_connection only when
    # the request declares a body. Fox's unconditional wrapper re-introduced the
    # body-less over-close bug upstream just fixed, so it is dropped.
    from . import csrf
    csrf.apply()
    from . import providers
    providers.apply()
    _log.warning("[fox-overlay] webui_patches.apply_all() complete (%d patch modules)", 5)
