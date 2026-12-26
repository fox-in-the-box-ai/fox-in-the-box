"""Phase 6 regression tests for fox_overlay.webui_patches.config.

Covers:
* Module-scope additions: _SETTINGS_DEFAULTS + _SETTINGS_BOOL_KEYS +
  _SETTINGS_ALLOWED_KEYS gain the Fox keys (allow-list membership is the
  #1034 regression — without it save_settings silently drops Fox keys).
* Function patches applied (sentinels set) for reload_config, save_settings,
  and (v0.7.4 #303) get_available_models wrap.
* Anchor self-check fires on drift in any of the patched functions.
* Idempotency across multiple apply() calls.
* Behavioral spot-check: bool-string coercion fixes the bool("false")=True
  bug.
* v0.7.4 #303 wrap behavior: OLLAMA group splice when daemon up; no-op
  when daemon down; no double-add when upstream already provides ollama;
  signature drift fails fast.
"""
import importlib
import sys

import pytest


# Upstream stub around the anchor regions. Refreshed to v0.52.763's shape:
# save_settings() persists only keys in the precomputed _SETTINGS_ALLOWED_KEYS
# (built at import from a snapshot of _SETTINGS_DEFAULTS minus an exclusion
# set). Fox keys injected via setdefault() after import are NOT in the
# allow-list unless the overlay adds them — modelling the #1034 regression.
# Trimmed to the bare minimum needed by the substitution anchors —
# unrelated code is collapsed to comments to keep the stub short.
_UPSTREAM_CONFIG_SOURCE = '''\
import os
import threading
from pathlib import Path
from types import SimpleNamespace

_cfg_cache = {}
_cfg_lock = threading.RLock()
_cfg_mtime = 0.0

_available_models_cache = None
_available_models_cache_ts = 0.0

DEFAULT_WORKSPACE = "/tmp"


def _get_config_path() -> Path:
    return Path("/tmp/fox-test-config.yaml")


def _delete_models_cache_on_disk():
    pass


def get_effective_default_model():
    return "test-model"


def resolve_default_workspace(p):
    return p


def load_settings():
    return {}


def get_config() -> dict:
    """Return the cached config dict, loading from disk if needed."""
    if not _cfg_cache:
        reload_config()
    return _cfg_cache


_cfg_path = None
_cfg_fingerprint = None


def _refresh_config_cache(config_path: Path | None = None) -> None:
    """Refresh _cfg_cache for config_path."""
    global _cfg_mtime, _cfg_path, _cfg_fingerprint
    if config_path is None:
        config_path = _get_config_path()
    _cfg_cache.clear()
    _old_cfg_mtime = _cfg_mtime
    _old_cfg_path = _cfg_path
    _cfg_path = config_path
    # ... upstream content collapsed ...
    # still hits the fast path without a cold run.
    if _old_cfg_mtime != 0.0 and _old_cfg_path == config_path:
        _delete_models_cache_on_disk()


def reload_config() -> None:
    """Reload config.yaml from the active profile's directory."""
    with _cfg_lock:
        _refresh_config_cache(_get_config_path())


_SETTINGS_DEFAULTS = {
    "theme": "system",
    "skin": "default",
    "password_hash": None,
}

_SETTINGS_BOOL_KEYS = {
    "show_thinking",
    "simplified_tool_calling",
    "api_redact_enabled",
}

# v0.52.763 re-anchor: precomputed at import time from a snapshot of
# _SETTINGS_DEFAULTS, minus an exclusion set. Keys added to _SETTINGS_DEFAULTS
# AFTER import (the overlay's setdefault additions) are absent here unless the
# overlay explicitly updates this set — the heart of #1034.
_SETTINGS_ALLOWED_KEYS = set(_SETTINGS_DEFAULTS.keys()) - {
    "password_hash",
}

_SETTINGS_LANG_RE = None  # placeholder


def _read_raw_settings_file():
    return {}


def _extract_persisted_speech_keys(raw):
    return set()


def save_settings(settings: dict) -> dict:
    """Save settings to disk. Returns the merged settings. Ignores unknown keys."""
    raw_settings = _read_raw_settings_file()
    persisted_speech_keys = _extract_persisted_speech_keys(raw_settings)
    current = load_settings()
    pending_theme = current.get("theme")
    pending_skin = current.get("skin")
    for k, v in settings.items():
        # v0.52.763: unknown / non-allow-listed keys are dropped here.
        if k in _SETTINGS_ALLOWED_KEYS:
            # Coerce bool keys
            if k in _SETTINGS_BOOL_KEYS:
                v = bool(v)
            current[k] = v
    theme_value = pending_theme
    skin_value = pending_skin
    # ... save to disk collapsed ...
    global DEFAULT_WORKSPACE
    if "default_workspace" in current:
        DEFAULT_WORKSPACE = resolve_default_workspace(current["default_workspace"])
    current["default_model"] = get_effective_default_model()
    return current


def _format_ollama_label(mid: str) -> str:
    """Stub of upstream's Ollama label formatter — strips the :tag for tests."""
    return mid.split(":", 1)[0] if ":" in mid else mid


def get_available_models(*, prefer_cache: bool = False, force_refresh: bool = False) -> dict:
    """Stub of upstream's picker assembly. Returns a fixed shape so the
    wrap can splice on top without needing upstream's full logic."""
    return {
        "active_provider": None,
        "default_model": "test-model",
        "groups": [
            {"provider": "OpenRouter", "provider_id": "openrouter", "models": [
                {"id": "test-or-model", "label": "Test OR Model"},
            ]},
        ],
    }
'''


def _install_stub(tmp_path, source, monkeypatch):
    api_dir = tmp_path / "api"
    api_dir.mkdir(exist_ok=True)
    (api_dir / "__init__.py").write_text("")
    (api_dir / "config.py").write_text(source)
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in list(sys.modules):
        if name == "api" or name.startswith("api."):
            del sys.modules[name]
    import api.config as fake_config  # noqa: F401
    return sys.modules["api.config"]


@pytest.fixture
def fresh_config(tmp_path, monkeypatch):
    fake_config = _install_stub(tmp_path, _UPSTREAM_CONFIG_SOURCE, monkeypatch)
    import fox_overlay.webui_patches.config as patch_mod
    importlib.reload(patch_mod)
    yield fake_config, patch_mod
    importlib.reload(patch_mod)
    for name in list(sys.modules):
        if name == "api" or name.startswith("api."):
            del sys.modules[name]


# ── apply() applies all 3 function patches + module-scope additions ──────

def test_apply_marks_all_function_sentinels(fresh_config):
    """Phase 8 (v0.51.84) — get_config patch dropped (upstream native mtime check)."""
    _u, patch_mod = fresh_config
    patch_mod.apply()
    assert getattr(_u._refresh_config_cache, "_fox_patched_refresh_config_cache", False) is True
    assert getattr(_u.save_settings, "_fox_patched_save_settings", False) is True
    # Sanity: get_config NOT patched anymore
    assert getattr(_u.get_config, "_fox_patched_get_config", False) is False


def test_apply_adds_fox_defaults(fresh_config):
    _u, patch_mod = fresh_config
    patch_mod.apply()
    for key in ("local_fallback_enabled", "hostname_prompted",
                "tailscale_login_server", "tailscale_advertise_routes",
                "tailscale_advertise_tags", "tailscale_accept_routes",
                "tailscale_accept_dns", "tailscale_exit_node",
                "ollama_custom_url"):
        assert key in _u._SETTINGS_DEFAULTS, f"missing default: {key}"


def test_apply_adds_fox_bool_keys(fresh_config):
    _u, patch_mod = fresh_config
    patch_mod.apply()
    for key in ("local_fallback_enabled", "hostname_prompted",
                "tailscale_accept_routes", "tailscale_accept_dns"):
        assert key in _u._SETTINGS_BOOL_KEYS, f"missing bool key: {key}"


def test_apply_adds_fox_keys_to_allowlist(fresh_config):
    """#1034: every Fox key must reach _SETTINGS_ALLOWED_KEYS, else
    save_settings() silently drops it (the v0.52.763 re-anchor gates writes
    on allow-list membership)."""
    _u, patch_mod = fresh_config
    patch_mod.apply()
    for key in ("local_fallback_enabled", "hostname_prompted",
                "tailscale_login_server", "tailscale_advertise_routes",
                "tailscale_advertise_tags", "tailscale_accept_routes",
                "tailscale_accept_dns", "tailscale_exit_node",
                "ollama_custom_url"):
        assert key in _u._SETTINGS_ALLOWED_KEYS, f"missing allow-list key: {key}"


def test_apply_preserves_upstream_defaults(fresh_config):
    """Fox additions must be additive; never overwrite upstream defaults."""
    _u, patch_mod = fresh_config
    pre_theme = _u._SETTINGS_DEFAULTS["theme"]
    patch_mod.apply()
    assert _u._SETTINGS_DEFAULTS["theme"] == pre_theme


def test_apply_is_idempotent(fresh_config):
    _u, patch_mod = fresh_config
    patch_mod.apply()
    defaults_count = len(_u._SETTINGS_DEFAULTS)
    bool_count = len(_u._SETTINGS_BOOL_KEYS)
    patch_mod.apply()  # second call — no-op
    assert len(_u._SETTINGS_DEFAULTS) == defaults_count
    assert len(_u._SETTINGS_BOOL_KEYS) == bool_count


# ── Behavioral check: bool-string coercion fix ───────────────────────────

def test_bool_string_false_does_not_flip_to_true(fresh_config):
    """Pre-patch: bool('false') == True. Patched: 'false' → False."""
    _u, patch_mod = fresh_config
    patch_mod.apply()
    result = _u.save_settings({"hostname_prompted": "false"})
    assert result.get("hostname_prompted") is False


def test_bool_string_true_recognized(fresh_config):
    _u, patch_mod = fresh_config
    patch_mod.apply()
    result = _u.save_settings({"local_fallback_enabled": "true"})
    assert result.get("local_fallback_enabled") is True


def test_bool_native_true_passes_through(fresh_config):
    _u, patch_mod = fresh_config
    patch_mod.apply()
    result = _u.save_settings({"local_fallback_enabled": True})
    assert result.get("local_fallback_enabled") is True


def test_bool_unrecognized_string_is_skipped(fresh_config):
    """Garbage string for a bool key — skip the setting, don't crash."""
    _u, patch_mod = fresh_config
    patch_mod.apply()
    # No prior value; skip means key absent from result
    result = _u.save_settings({"local_fallback_enabled": "maybe"})
    assert "local_fallback_enabled" not in result


# ── Anchor drift detection ───────────────────────────────────────────────

def test_anchor_drift_in_refresh_config_cache_fails_fast(tmp_path, monkeypatch):
    """Drop the multi-var global declaration → patch can't find new anchor."""
    drifted = _UPSTREAM_CONFIG_SOURCE.replace(
        "    global _cfg_mtime, _cfg_path, _cfg_fingerprint\n    if config_path is None:\n",
        "    if config_path is None:\n",
    )
    _install_stub(tmp_path, drifted, monkeypatch)
    import fox_overlay.webui_patches.config as patch_mod
    importlib.reload(patch_mod)
    with pytest.raises(AssertionError, match="anchor expected EXACTLY ONCE"):
        patch_mod.apply()
    importlib.reload(patch_mod)
    for name in list(sys.modules):
        if name == "api" or name.startswith("api."):
            del sys.modules[name]


def test_signature_drift_in_save_settings_fails_fast(tmp_path, monkeypatch):
    drifted = _UPSTREAM_CONFIG_SOURCE.replace(
        "def save_settings(settings: dict) -> dict:",
        "def save_settings(settings: dict, force: bool = False) -> dict:",
    )
    _install_stub(tmp_path, drifted, monkeypatch)
    import fox_overlay.webui_patches.config as patch_mod
    importlib.reload(patch_mod)
    with pytest.raises(AssertionError, match="save_settings signature drift"):
        patch_mod.apply()
    importlib.reload(patch_mod)
    for name in list(sys.modules):
        if name == "api" or name.startswith("api."):
            del sys.modules[name]


# ── #1034 fail-loud: a Fox key that never reaches the save_settings gate ──

def test_apply_raises_when_fox_key_dropped_from_allowlist(tmp_path, monkeypatch):
    """#1034 shipped a silent 9-key drop in v0.7.73: the overlay added Fox keys to
    _SETTINGS_DEFAULTS but they never reached _SETTINGS_ALLOWED_KEYS, so every
    Fox-key write was dropped. The post-additions invariant must now FAIL LOUD when
    that happens again.

    Model it faithfully: _SETTINGS_ALLOWED_KEYS.update() silently drops one Fox key
    (as a future upstream gate would), so apply() runs its module-additions block
    yet the key still doesn't land — and the guard must raise AssertionError naming
    it. The dropped key is read from the overlay's own _FOX_DEFAULTS so the test
    moves with upstream."""
    import fox_overlay.webui_patches.config as patch_mod
    dropped = sorted(patch_mod._FOX_DEFAULTS)[0]

    drop_set_src = (
        "class _FoxDropSet(set):\n"
        "    # #1034: a gate that swallows one Fox key on update().\n"
        f"    _drop = {dropped!r}\n"
        "    def update(self, *others):\n"
        "        for other in others:\n"
        "            super().update(k for k in other if k != self._drop)\n"
        "\n"
        "_SETTINGS_ALLOWED_KEYS = _FoxDropSet(set(_SETTINGS_DEFAULTS.keys()) - {\n"
        '    "password_hash",\n'
        "})"
    )
    drifted = _UPSTREAM_CONFIG_SOURCE.replace(
        "_SETTINGS_ALLOWED_KEYS = set(_SETTINGS_DEFAULTS.keys()) - {\n"
        '    "password_hash",\n'
        "}",
        drop_set_src,
    )
    assert drifted != _UPSTREAM_CONFIG_SOURCE, "allow-list definition not found in stub"

    _install_stub(tmp_path, drifted, monkeypatch)
    importlib.reload(patch_mod)
    with pytest.raises(AssertionError) as excinfo:
        patch_mod.apply()
    message = str(excinfo.value)
    assert dropped in message, f"raise must name the dropped key {dropped!r}"
    assert "_SETTINGS_ALLOWED_KEYS" in message
    importlib.reload(patch_mod)
    for name in list(sys.modules):
        if name == "api" or name.startswith("api."):
            del sys.modules[name]


# ── v0.7.4 #303: get_available_models wrap (local Ollama splice) ─────────

def _stub_ollama_get_models(monkeypatch, running, models):
    """Replace fox_overlay.webui_modules.ollama.get_models with a stub.
    Each entry in ``models`` should be a dict with a 'name' key."""
    fake_status = {
        "running": running,
        "host": "http://127.0.0.1:11434" if running else "",
        "models": models,
        "total_size_bytes": 0,
    }
    from fox_overlay.webui_modules import ollama as _fox_ollama
    monkeypatch.setattr(_fox_ollama, "get_models", lambda: fake_status)


def test_apply_marks_get_available_models_sentinel(fresh_config):
    _u, patch_mod = fresh_config
    patch_mod.apply()
    assert getattr(_u.get_available_models, "_fox_patched_get_available_models", False) is True


def test_picker_gets_ollama_group_when_daemon_up(fresh_config, monkeypatch):
    _u, patch_mod = fresh_config
    _stub_ollama_get_models(monkeypatch, running=True, models=[
        {"name": "phi4-mini:latest"},
        {"name": "llama3.1:8b"},
    ])
    patch_mod.apply()
    result = _u.get_available_models()
    ollama_groups = [g for g in result["groups"] if g.get("provider") == "Ollama"]
    assert len(ollama_groups) == 1, "expected exactly one OLLAMA group"
    g = ollama_groups[0]
    assert g["provider"] == "Ollama"
    assert g["provider_id"] == "custom"
    model_ids = {m["id"] for m in g["models"]}
    assert model_ids == {"phi4-mini:latest", "llama3.1:8b"}
    # Labels go through _format_ollama_label
    labels = {m["label"] for m in g["models"]}
    assert labels == {"phi4-mini", "llama3.1"}


def test_picker_has_ollama_hint_when_daemon_down(fresh_config, monkeypatch):
    # v0.7.18 #337: Ollama group ALWAYS present, even when daemon is down.
    # Pre-#337 these asserted ollama_groups == []; updated to match current behavior.
    _u, patch_mod = fresh_config
    _stub_ollama_get_models(monkeypatch, running=False, models=[])
    patch_mod.apply()
    result = _u.get_available_models()
    ollama_groups = [g for g in result["groups"] if g.get("provider") == "Ollama"]
    assert len(ollama_groups) == 1
    # Hint placeholder present — tells user to install Ollama
    hint_ids = [m["id"] for m in ollama_groups[0].get("models", [])]
    assert any(h.startswith("__ollama_hint:") for h in hint_ids)
    # Upstream groups untouched
    assert any(g.get("provider_id") == "openrouter" for g in result["groups"])


def test_picker_has_ollama_hint_when_daemon_up_no_models(fresh_config, monkeypatch):
    # v0.7.18 #337: group present with "pull a model" hint when daemon is up but no models pulled.
    _u, patch_mod = fresh_config
    _stub_ollama_get_models(monkeypatch, running=True, models=[])
    patch_mod.apply()
    result = _u.get_available_models()
    ollama_groups = [g for g in result["groups"] if g.get("provider") == "Ollama"]
    assert len(ollama_groups) == 1, "Ollama group must always be present (v0.7.18 #337)"
    hint_ids = [m["id"] for m in ollama_groups[0].get("models", [])]
    assert any(h.startswith("__ollama_hint:") for h in hint_ids)


def test_picker_no_double_add_if_upstream_already_has_ollama(fresh_config, monkeypatch):
    """Future-proof: if upstream lands its own ollama branch, we don't duplicate."""
    _u, patch_mod = fresh_config
    _stub_ollama_get_models(monkeypatch, running=True, models=[{"name": "phi4-mini"}])
    patch_mod.apply()
    # Simulate upstream returning an OLLAMA group already
    def _upstream_already_has_ollama(*, prefer_cache: bool = False, force_refresh: bool = False) -> dict:
        return {
            "active_provider": None,
            "default_model": "test-model",
            "groups": [
                {"provider": "Ollama", "provider_id": "ollama", "models": [
                    {"id": "upstream-model", "label": "upstream-model"},
                ]},
            ],
        }
    # Re-wrap by replacing the underlying upstream callable in the closure.
    # Easiest path: replace the module-level function with our new shape,
    # reset sentinel, re-wrap.
    delattr(_u.get_available_models, "_fox_patched_get_available_models")
    _u.get_available_models = _upstream_already_has_ollama
    patch_mod._wrap_get_available_models(_u)
    result = _u.get_available_models()
    ollama_groups = [g for g in result["groups"] if g.get("provider_id") == "ollama"]
    assert len(ollama_groups) == 1, "should not double-add when upstream already provides ollama"
    # The upstream-provided one should be preserved (we no-op, don't replace)
    assert ollama_groups[0]["models"][0]["id"] == "upstream-model"


def test_picker_skips_malformed_model_entries(fresh_config, monkeypatch):
    """Defensive: bad entries in the Ollama daemon response shouldn't crash."""
    _u, patch_mod = fresh_config
    _stub_ollama_get_models(monkeypatch, running=True, models=[
        {"name": "good-model"},
        {"name": ""},          # empty name → skip
        {"no_name_key": True}, # missing name → skip
        "not-a-dict",          # not a dict → skip
        None,                  # None → skip
    ])
    patch_mod.apply()
    result = _u.get_available_models()
    ollama_groups = [g for g in result["groups"] if g.get("provider") == "Ollama"]
    assert len(ollama_groups) == 1
    assert [m["id"] for m in ollama_groups[0]["models"]] == ["good-model"]


def test_signature_drift_in_get_available_models_fails_fast(tmp_path, monkeypatch):
    """If upstream changes the picker signature, the wrap must fail loudly."""
    drifted = _UPSTREAM_CONFIG_SOURCE.replace(
        "def get_available_models(*, prefer_cache: bool = False, force_refresh: bool = False) -> dict:",
        "def get_available_models(workspace: str = '/tmp') -> dict:",
    )
    _install_stub(tmp_path, drifted, monkeypatch)
    import fox_overlay.webui_patches.config as patch_mod
    importlib.reload(patch_mod)
    with pytest.raises(AssertionError, match="get_available_models signature drift"):
        patch_mod.apply()
    importlib.reload(patch_mod)
    for name in list(sys.modules):
        if name == "api" or name.startswith("api."):
            del sys.modules[name]


# ── Behavioral check: string keys round-trip (never bool-coerced) ─────────

def test_string_key_round_trips(fresh_config):
    """Allow-listed string keys (ollama_custom_url, tailscale_login_server)
    must persist their value byte-for-byte — bool coercion applies only to
    _SETTINGS_BOOL_KEYS. Only bool keys were exercised before (#1048), so a
    stray coercion of a string key would have gone unnoticed."""
    _u, patch_mod = fresh_config
    patch_mod.apply()
    result = _u.save_settings({"ollama_custom_url": "http://x",
                               "tailscale_login_server": "https://hs.example"})
    assert result.get("ollama_custom_url") == "http://x"
    assert result.get("tailscale_login_server") == "https://hs.example"
