"""Phase 5 regression tests for fox_overlay.webui_modules.local_fallback.

Covers dispatcher wrapper shape + the mixed status-code semantics
inherited from pre-migration routes.py:
  /enable, /disable → default 200 (no ok-check)
  /activate → 200 if result.get("ok") else 400
"""

import importlib
import sys

import pytest


@pytest.fixture
def fresh_dispatch_and_module(monkeypatch):
    """Reload dispatch + local_fallback module so register_* fires fresh."""
    fake_helpers = type(sys)("api.helpers")

    def _j(handler, payload, status=200, extra_headers=None):
        handler.responses.append({"status": status, "payload": payload})

    def _read_body(handler):
        return getattr(handler, "_body", {})

    def _bad(handler, msg, status=400):
        _j(handler, {"error": msg}, status=status)

    fake_helpers.j = _j
    fake_helpers.read_body = _read_body
    fake_helpers.bad = _bad
    fake_api = type(sys)("api")
    fake_api.helpers = fake_helpers
    monkeypatch.setitem(sys.modules, "api", fake_api)
    monkeypatch.setitem(sys.modules, "api.helpers", fake_helpers)

    import fox_overlay.dispatch as d

    importlib.reload(d)
    import fox_overlay.webui_modules.local_fallback as m

    importlib.reload(m)
    yield d, m
    importlib.reload(d)
    importlib.reload(m)


class _FakeHandler:
    def __init__(self, body=None):
        self._body = body or {}
        self.responses = []


# ── registration ────────────────────────────────────────────────────────────


def test_module_registers_get_and_post(fresh_dispatch_and_module):
    d, _m = fresh_dispatch_and_module
    assert "/api/local-fallback/" in d.GET_TABLE
    assert "/api/local-fallback/" in d.POST_TABLE


# ── GET routing ─────────────────────────────────────────────────────────────


def test_get_status(fresh_dispatch_and_module, monkeypatch):
    d, m = fresh_dispatch_and_module
    monkeypatch.setattr(
        m, "handle_get_status", lambda h: {"enabled": False, "ready": False}
    )
    from urllib.parse import urlparse

    h = _FakeHandler()
    assert d.handle_get(h, urlparse("/api/local-fallback/status")) is True
    assert h.responses[-1]["payload"] == {"enabled": False, "ready": False}


def test_get_remote_health(fresh_dispatch_and_module, monkeypatch):
    d, m = fresh_dispatch_and_module
    monkeypatch.setattr(m, "handle_get_remote_health", lambda h: {"healthy": True})
    from urllib.parse import urlparse

    h = _FakeHandler()
    assert d.handle_get(h, urlparse("/api/local-fallback/remote-health")) is True
    assert h.responses[-1]["payload"] == {"healthy": True}


def test_get_unknown_subpath_falls_through(fresh_dispatch_and_module):
    d, _m = fresh_dispatch_and_module
    from urllib.parse import urlparse

    h = _FakeHandler()
    assert d.handle_get(h, urlparse("/api/local-fallback/nonexistent")) is False


# ── POST routing — note the mixed status-code semantics ────────────────────


def test_post_enable_returns_200_regardless_of_ok(
    fresh_dispatch_and_module, monkeypatch
):
    """Pre-migration parity: /enable always 200, even if result.ok=False."""
    d, m = fresh_dispatch_and_module
    monkeypatch.setattr(
        m,
        "handle_post_enable",
        lambda h, body: {"ok": False, "error": "missing binary"},
    )
    from urllib.parse import urlparse

    h = _FakeHandler(body={})
    assert d.handle_post(h, urlparse("/api/local-fallback/enable")) is True
    assert h.responses[-1]["status"] == 200  # NOT 400 — pre-migration always-200


def test_post_disable_returns_200_regardless_of_ok(
    fresh_dispatch_and_module, monkeypatch
):
    d, m = fresh_dispatch_and_module
    monkeypatch.setattr(
        m, "handle_post_disable", lambda h, body: {"ok": False, "error": "not enabled"}
    )
    from urllib.parse import urlparse

    h = _FakeHandler(body={})
    assert d.handle_post(h, urlparse("/api/local-fallback/disable")) is True
    assert h.responses[-1]["status"] == 200  # NOT 400


def test_post_activate_ok_status_200(fresh_dispatch_and_module, monkeypatch):
    d, m = fresh_dispatch_and_module
    monkeypatch.setattr(
        m, "handle_post_activate", lambda h, body: {"ok": True, "model": "llama"}
    )
    from urllib.parse import urlparse

    h = _FakeHandler(body={})
    assert d.handle_post(h, urlparse("/api/local-fallback/activate")) is True
    assert h.responses[-1]["status"] == 200


def test_post_activate_failure_status_400(fresh_dispatch_and_module, monkeypatch):
    """/activate IS ok-checked — pre-migration uses standard pattern."""
    d, m = fresh_dispatch_and_module
    monkeypatch.setattr(
        m, "handle_post_activate", lambda h, body: {"ok": False, "error": "no model"}
    )
    from urllib.parse import urlparse

    h = _FakeHandler(body={})
    assert d.handle_post(h, urlparse("/api/local-fallback/activate")) is True
    assert h.responses[-1]["status"] == 400


def test_post_unknown_subpath_falls_through(fresh_dispatch_and_module):
    d, _m = fresh_dispatch_and_module
    from urllib.parse import urlparse

    h = _FakeHandler()
    assert d.handle_post(h, urlparse("/api/local-fallback/nonexistent")) is False


# ── prefix-boundary safety ──────────────────────────────────────────────────


def test_prefix_does_not_match_adjacent_paths(fresh_dispatch_and_module):
    d, _m = fresh_dispatch_and_module
    from urllib.parse import urlparse

    h = _FakeHandler()
    assert d.handle_get(h, urlparse("/api/local-fallbackx")) is False
    assert d.handle_get(h, urlparse("/api/local-fallback-x/status")) is False


# ── #902: download-manager import path resolves (was api.models_download) ──


def test_enable_has_no_import_errors(fresh_dispatch_and_module, monkeypatch):
    """#902: enable() must resolve the migrated models_download module — no
    'No module named' / start_download: / schedule_llama_server: in errors[]."""
    _d, m = fresh_dispatch_and_module
    import fox_overlay.webui_modules.models_download as md

    monkeypatch.setattr(m, "set_enabled", lambda v: None)
    monkeypatch.setattr(m, "start_llama_server", lambda: {"ok": True})
    monkeypatch.setattr(m, "get_status", lambda: {})
    monkeypatch.setattr(md, "_is_final_present", lambda model: True)

    result = m.enable()
    assert not result.get("errors")
    assert not result.get("error")


def test_get_status_no_import_failure(fresh_dispatch_and_module, monkeypatch):
    """#902: get_status() must resolve list_models — a broken import used to
    swallow to model=None → ui_state 'missing-model-registry'."""
    _d, m = fresh_dispatch_and_module
    import fox_overlay.webui_modules.models_download as md

    monkeypatch.setattr(m, "is_enabled", lambda: True)
    monkeypatch.setattr(m, "supervisor_status", lambda: "RUNNING")
    monkeypatch.setattr(m, "_server_healthy", lambda: True)
    monkeypatch.setattr(
        md,
        "list_models",
        lambda: {"models": [{"id": m.MODEL_ID, "installed": True, "state": {}}]},
    )

    status = m.get_status()
    assert status["ui_state"] != "missing-model-registry"
    assert status["model_installed"] is True


def test_no_stale_api_models_download_import():
    """Cheap regression lock: the pre-Phase-5 import path must not return."""
    import pathlib

    src = (
        pathlib.Path(__file__).resolve().parent.parent
        / "fox_overlay"
        / "webui_modules"
        / "local_fallback.py"
    )
    text = src.read_text(encoding="utf-8")
    assert "from api.models_download" not in text
    assert "import api.models_download" not in text


# ── #1035: auto-resume local fallback after container restart ───────────────


def test_resume_once_noop_when_disabled(fresh_dispatch_and_module, monkeypatch):
    """Opt-in off → _resume_once does nothing (no start, no download)."""
    _d, m = fresh_dispatch_and_module
    monkeypatch.setattr(m, "is_enabled", lambda: False)

    started: list[int] = []
    monkeypatch.setattr(m, "start_llama_server", lambda: started.append(1))

    m._resume_once()
    assert started == []


def test_resume_once_starts_when_enabled_and_model_present(
    fresh_dispatch_and_module, monkeypatch
):
    """Opt-in on + model on disk → start_llama_server called exactly once."""
    _d, m = fresh_dispatch_and_module
    import fox_overlay.webui_modules.models_download as md

    monkeypatch.setattr(m, "is_enabled", lambda: True)
    monkeypatch.setattr(md, "_is_final_present", lambda model: True)

    started: list[int] = []
    monkeypatch.setattr(
        m, "start_llama_server", lambda: started.append(1) or {"ok": True}
    )

    m._resume_once()
    assert started == [1]


def test_resume_once_model_absent_no_start_no_download(
    fresh_dispatch_and_module, monkeypatch
):
    """Opt-in on but model missing → no start AND no download kicked off.
    A multi-GB pull on boot would be a surprise; resume stays a no-op."""
    _d, m = fresh_dispatch_and_module
    import fox_overlay.webui_modules.models_download as md

    monkeypatch.setattr(m, "is_enabled", lambda: True)
    monkeypatch.setattr(md, "_is_final_present", lambda model: False)

    started: list[int] = []
    downloaded: list[str] = []
    monkeypatch.setattr(m, "start_llama_server", lambda: started.append(1))
    monkeypatch.setattr(
        md, "start_download", lambda model_id: downloaded.append(model_id)
    )

    m._resume_once()
    assert started == []
    assert downloaded == []


def test_resume_once_swallows_start_failure(fresh_dispatch_and_module, monkeypatch):
    """A start failure must not propagate out of the boot-resume worker."""
    _d, m = fresh_dispatch_and_module
    import fox_overlay.webui_modules.models_download as md

    monkeypatch.setattr(m, "is_enabled", lambda: True)
    monkeypatch.setattr(md, "_is_final_present", lambda model: True)

    def _boom():
        raise RuntimeError("supervisorctl exploded")

    monkeypatch.setattr(m, "start_llama_server", _boom)

    # Must not raise.
    m._resume_once()


def test_resume_on_boot_spawns_daemon_thread_without_blocking(
    fresh_dispatch_and_module, monkeypatch
):
    """resume_on_boot returns immediately while _resume_once runs in a named
    daemon thread (mirrors enable()'s offload so webui boot never blocks)."""
    _d, m = fresh_dispatch_and_module
    import threading

    started = threading.Event()
    release = threading.Event()
    worker_done = threading.Event()
    captured: dict[str, object] = {}

    def _fake_resume():
        captured["name"] = threading.current_thread().name
        captured["daemon"] = threading.current_thread().daemon
        started.set()
        release.wait(timeout=5.0)
        worker_done.set()

    monkeypatch.setattr(m, "_resume_once", _fake_resume)

    # Returns even though _resume_once is still blocked on `release`.
    m.resume_on_boot()

    # The property the test name claims: resume_on_boot did NOT wait for the
    # worker. A regression that spawned the thread and then join()-ed it would
    # have blocked here until worker_done, so worker_done must be clear.
    assert not worker_done.is_set()

    assert started.wait(timeout=5.0), "worker thread never ran"
    assert captured["name"] == "local-fallback-boot-resume"
    assert captured["daemon"] is True
    release.set()  # let the daemon thread finish cleanly
    assert worker_done.wait(timeout=5.0)
