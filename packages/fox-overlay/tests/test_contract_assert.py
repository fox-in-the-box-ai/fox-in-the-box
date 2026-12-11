"""Unit tests for scripts/contract_assert.py (#1012).

contract_assert.py is the producer-side instance-contract release gate: a
stdlib-only black-box HTTP probe that blocks image promotion on a contract
regression. Until now it had no tests, so a change that silently stopped
detecting a violation would ship undetected.

These tests load the script by path (it lives in scripts/, not a package) and
drive it against a HAND-ROLLED stdlib http.server fake instance — no mock
framework. Each test stands up its own ephemeral-port server bound to
loopback and tears it down, so there is no shared state. The fake's responses
are plain per-path callables the test supplies, so a single test can make one
surface non-conformant while every other surface stays valid.

Covered: the all-surfaces pass case, the overflow fast-path pass case, and the
seven regression classes the probe exists to catch — version leak,
auth-boundary breach, /readyz fail-open, /readyz schema drift, contract-version
mismatch, missing skillset, and the overflow non-200.
"""

from __future__ import annotations

import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[3]
_CONTRACT_ASSERT_PATH = _REPO_ROOT / "scripts" / "contract_assert.py"


def _load_contract_assert():
    """Import scripts/contract_assert.py by path (stdlib-only module)."""
    spec = importlib.util.spec_from_file_location(
        "contract_assert_probe", _CONTRACT_ASSERT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ca = _load_contract_assert()

_FIVE_KEYS = ("http_server", "agent_runtime", "vector_store", "config_loaded", "memory")
_AUTH_SECRET = "contract-probe-secret"


def _conformant_behaviors():
    """Map path -> callable(authed) -> (status, body). Body is a dict (emitted
    as JSON), raw bytes, or None. This is a fully contract-conformant instance;
    tests override exactly one path to introduce a single regression."""

    def health(_authed):
        return 200, {"status": "ok"}

    def readyz(_authed):
        return 200, {"ready": True, "checks": {k: {"ok": True} for k in _FIVE_KEYS}}

    def capabilities(authed):
        if not authed:
            return 401, {"error": "auth required"}
        return 200, {"contract_version": "2.0.0", "capabilities": {"chat": True}}

    def version(authed):
        if not authed:
            return 401, {"error": "auth required"}
        return 200, {
            "runtime": "hermes",
            "overlay_version": "v9.9.9",
            "runtime_version": "v2026.9.21",
            "contract_version": "2.0.0",
        }

    def skillset(authed):
        if not authed:
            return 401, {"error": "auth required"}
        return 200, {
            "name": "fox-contract-probe",
            "version": "1.0",
            "contract_version": "2.0.0",
            "data_sources": [],
            "capabilities_declared": [],
        }

    return {
        "/health": health,
        "/readyz": readyz,
        "/capabilities": capabilities,
        "/version": version,
        "/skillset": skillset,
    }


class _FakeInstance:
    """A hand-rolled stdlib http.server fake of a Fox instance.

    No mock framework: every response comes from a plain callable the test
    supplies, and all state lives on this object. Bound to an ephemeral
    loopback port; stop() shuts the server down so each test is isolated.
    """

    def __init__(self, behaviors, auth_secret=_AUTH_SECRET):
        self.behaviors = behaviors
        self.auth_secret = auth_secret
        auth_header = ca.FOX_AUTH_HEADER
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):  # keep test output clean
                pass

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                authed = self.headers.get(auth_header) == fake.auth_secret
                responder = fake.behaviors.get(path)
                if responder is None:
                    self._emit(404, {"error": "not found"})
                    return
                status, body = responder(authed)
                self._emit(status, body)

            def _emit(self, status, body):
                if isinstance(body, bytes):
                    payload, ctype = body, "text/plain"
                elif body is None:
                    payload, ctype = b"", "text/plain"
                else:
                    payload = json.dumps(body).encode("utf-8")
                    ctype = "application/json"
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host, self.port = self._server.server_address[:2]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.stop()

    def stop(self):
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)

    def probe(self):
        return ca.Probe(self.host, self.port, self.auth_secret)


def _run_surfaces(
    inst,
    *,
    expected_version="v9.9.9",
    expected_cv="2.0.0",
    skillset="fox-contract-probe",
):
    """Mirror main()'s surface sequence (1-7, minus the overflow fast-path)."""
    probe = inst.probe()
    rep = ca.Report()
    ca.assert_health(probe, rep)
    ca.assert_readyz(probe, rep)
    caps = ca.assert_capabilities(probe, rep)
    ver = ca.assert_version(probe, rep, expected_version)
    ca.assert_skillset(probe, rep, skillset)
    ca.assert_auth_boundary(probe, rep)
    ca.assert_contract_compat(rep, caps, ver, expected_cv)
    return rep


# ── pass cases ────────────────────────────────────────────────────────────


def test_all_surfaces_pass_on_conformant_instance():
    with _FakeInstance(_conformant_behaviors()) as inst:
        rep = _run_surfaces(inst)
    assert rep.failures == [], rep.failures


def test_overflow_fastpath_passes_when_health_stays_200(monkeypatch):
    # The fast-path probe has its own fixed internal sleeps; neutralize them so
    # the test never actually sleeps (web rule §8.4 — no bare sleep in tests).
    monkeypatch.setattr(ca.time, "sleep", lambda *_a, **_k: None)
    with _FakeInstance(_conformant_behaviors()) as inst:
        rep = ca.Report()
        ca.assert_health_overflow_fastpath(
            inst.probe(), rep, n_hold=0, hold_s=0.0, n_probes=3
        )
    assert rep.failures == [], rep.failures


# ── the seven regression classes ───────────────────────────────────────────


def test_version_leak_is_caught():
    """overlay_version (Fox) must differ from runtime_version (upstream)."""
    behaviors = _conformant_behaviors()

    def leaked_version(authed):
        if not authed:
            return 401, {"error": "auth required"}
        return 200, {
            "runtime": "hermes",
            "overlay_version": "v2026.9.21",  # leaks the upstream version
            "runtime_version": "v2026.9.21",
            "contract_version": "2.0.0",
        }

    behaviors["/version"] = leaked_version
    with _FakeInstance(behaviors) as inst:
        rep = ca.Report()
        ca.assert_version(inst.probe(), rep, "")
    assert any("overlay_version != runtime_version" in f for f in rep.failures)


def test_auth_boundary_breach_is_caught():
    """Unauthenticated /capabilities must not leak the contract body at 200."""
    behaviors = _conformant_behaviors()

    def leaky_caps(_authed):  # serves the contract body even without auth
        return 200, {"contract_version": "2.0.0", "capabilities": {}}

    behaviors["/capabilities"] = leaky_caps
    with _FakeInstance(behaviors) as inst:
        rep = ca.Report()
        ca.assert_auth_boundary(inst.probe(), rep)
    assert any(f.startswith("auth-boundary") and "gated" in f for f in rep.failures)


def test_readyz_fail_open_is_caught():
    """ready must be the strict AND of the checks, never true while one is down."""
    behaviors = _conformant_behaviors()

    def fail_open(_authed):
        checks = {k: {"ok": True} for k in _FIVE_KEYS}
        checks["memory"] = {"ok": False}
        return 200, {"ready": True, "checks": checks}  # fail-open: ready stayed True

    behaviors["/readyz"] = fail_open
    with _FakeInstance(behaviors) as inst:
        rep = ca.Report()
        ca.assert_readyz(inst.probe(), rep)
    assert any("strict AND" in f for f in rep.failures)


def test_readyz_schema_drift_is_caught():
    """The checks object must carry exactly the five contract keys."""
    behaviors = _conformant_behaviors()

    def drifted(_authed):
        checks = {k: {"ok": True} for k in _FIVE_KEYS if k != "memory"}
        return 200, {"ready": False, "checks": checks}

    behaviors["/readyz"] = drifted
    with _FakeInstance(behaviors) as inst:
        rep = ca.Report()
        ca.assert_readyz(inst.probe(), rep)
    assert any("five keys" in f for f in rep.failures)


def test_contract_version_mismatch_is_caught():
    """contract_version must equal the pinned value and agree across endpoints."""
    behaviors = _conformant_behaviors()

    def wrong_cv(authed):
        if not authed:
            return 401, {"error": "auth required"}
        return 200, {"contract_version": "1.0.0", "capabilities": {}}

    behaviors["/capabilities"] = wrong_cv
    with _FakeInstance(behaviors) as inst:
        probe = inst.probe()
        rep = ca.Report()
        caps = ca.assert_capabilities(probe, rep)
        ver = ca.assert_version(probe, rep, "")
        ca.assert_contract_compat(rep, caps, ver, "2.0.0")
    assert any(f.startswith("contract-compat") for f in rep.failures)


def test_missing_skillset_is_caught():
    """A missing /skillset manifest (404) is a contract violation."""
    behaviors = _conformant_behaviors()

    def missing(_authed):
        return 404, {"error": "no skillset mounted"}

    behaviors["/skillset"] = missing
    with _FakeInstance(behaviors) as inst:
        rep = ca.Report()
        ca.assert_skillset(inst.probe(), rep, "fox-contract-probe")
    assert any(f.startswith("/skillset") for f in rep.failures)


def test_overflow_non_200_is_caught(monkeypatch):
    """A completed non-200 /health under load is the 503-overflow regression."""
    monkeypatch.setattr(ca.time, "sleep", lambda *_a, **_k: None)
    behaviors = _conformant_behaviors()

    def saturated_health(_authed):
        return 503, {"status": "overflow"}

    behaviors["/health"] = saturated_health
    with _FakeInstance(behaviors) as inst:
        rep = ca.Report()
        ca.assert_health_overflow_fastpath(
            inst.probe(), rep, n_hold=0, hold_s=0.0, n_probes=2
        )
    assert any(f.startswith("/health overflow") for f in rep.failures)


# ── wait_for_ready (awaitReady warm-up poll, #1071) ─────────────────────────


def test_wait_for_ready_returns_true_after_transient_503(monkeypatch):
    """/readyz that is 503 then 200 (the vector_store/memory warm-up race) is
    polled past the transient 503 — wait_for_ready returns True. Fixed clock so
    the 200 ends the loop, not the deadline (web rule §8.3 — no wall-clock)."""
    monkeypatch.setattr(ca.time, "sleep", lambda *_a, **_k: None)
    monkeypatch.setattr(ca.time, "monotonic", lambda: 0.0)
    calls = {"n": 0}

    def warming_readyz(_authed):
        calls["n"] += 1
        if calls["n"] == 1:
            return 503, {
                "ready": False,
                "checks": {k: {"ok": False} for k in _FIVE_KEYS},
            }
        return 200, {"ready": True, "checks": {k: {"ok": True} for k in _FIVE_KEYS}}

    behaviors = _conformant_behaviors()
    behaviors["/readyz"] = warming_readyz
    with _FakeInstance(behaviors) as inst:
        assert ca.wait_for_ready(inst.probe(), timeout_s=5.0) is True
    assert calls["n"] >= 2  # it actually polled past the first 503


def test_wait_for_ready_times_out_on_stuck_503(monkeypatch):
    """/readyz stuck at 503 (a genuine never-ready instance, not a race) makes
    wait_for_ready return False without raising; assert_readyz then records the
    failure, so the gate keeps its teeth. Deadline crossed via a fake clock."""
    monkeypatch.setattr(ca.time, "sleep", lambda *_a, **_k: None)
    ticks = iter([0.0, 1.0, 2.0] + [1000.0] * 10)
    monkeypatch.setattr(ca.time, "monotonic", lambda: next(ticks))

    def stuck_readyz(_authed):
        return 503, {"ready": False, "checks": {k: {"ok": False} for k in _FIVE_KEYS}}

    behaviors = _conformant_behaviors()
    behaviors["/readyz"] = stuck_readyz
    with _FakeInstance(behaviors) as inst:
        assert ca.wait_for_ready(inst.probe(), timeout_s=5.0) is False
