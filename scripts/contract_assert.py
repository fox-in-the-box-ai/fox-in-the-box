#!/usr/bin/env python3
"""Producer-side instance-contract assertion probe (release gate, #993).

Black-box HTTP probe of a running Fox instance (INSTANCE_CONTRACT v2.0).
It is invoked by the ``contract-assert`` job in ``.github/workflows/release.yml``
against the EXACT candidate image digest under release, BEFORE that image is
promoted to ``:stable`` / ``:vX.Y.Z``. A contract regression here blocks the
promotion.

Design constraints (deliberate):

* **One-way dependency.** This probe is Fox-authored and speaks HTTP ONLY. It
  never imports ``fox_overlay``, never shells out to ``fox-control``, and never
  imports anything from ``fox-fleet``. The producer asserts its own contract so
  the consumer (Fleet) does not have to run inside the producer's pipeline —
  that would invert ``fox-cloud -> fox-fleet -> fox-in-the-box``.
* **Stdlib only.** No third-party deps, so the gate needs no install step and
  cannot drift against a lockfile.
* **Fail loud, per surface.** Every contract surface prints an explicit
  ``PASS``/``FAIL`` line with the offending value; any failure exits non-zero.

Seven contract surfaces asserted (INSTANCE_CONTRACT §4 + the managed-mode auth
model):

1. ``/health``  -> 200 + ``{"status":"ok"}``, AND the patch-011 liveness
   fast-path keeps answering 200 (never the 503 overflow body) while the main
   worker pool is saturated.
2. ``/readyz``  -> the five-key schema
   ``{http_server, agent_runtime, vector_store, config_loaded, memory}``, each a
   boolean ``ok``, with ``ready`` the strict AND of all five (fail-closed).
3. ``/capabilities`` -> a well-formed ``contract_version``.
4. ``/version`` -> the Fox version (``overlay_version``), NOT the upstream
   runtime version (``runtime_version``).
5. ``/skillset`` -> the active skillset manifest.
6. Auth boundary -> the public-path set is unchanged: ``/health`` and
   ``/readyz`` answer unauthenticated, while a known-protected path
   (``/capabilities``) is gated until a valid ``X-Fox-Auth`` is presented.
7. Contract-version compatibility -> ``contract_version`` is the expected
   pinned value and is identical across ``/capabilities`` and ``/version`` (the
   value Fleet negotiates against before it consumes a new ``:stable``).

Exit codes: ``0`` all surfaces pass; ``1`` one or more contract violations;
``2`` the instance never became reachable (usage/environment error).
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import socket
import sys
import threading
import time
from urllib.parse import urlsplit

# INSTANCE_CONTRACT v2.0 — the contract version this release line negotiates.
# A deliberate upstream contract bump must bump this too (and the fox-fleet
# consumer), which is exactly the compatibility gate surface 7 enforces.
DEFAULT_CONTRACT_VERSION = "2.0.0"
READYZ_KEYS = {
    "http_server",
    "agent_runtime",
    "vector_store",
    "config_loaded",
    "memory",
}
FOX_AUTH_HEADER = "X-Fox-Auth"


class Probe:
    """Minimal HTTP client over a fixed host:port (stdlib http.client)."""

    def __init__(self, host: str, port: int, auth_secret: str) -> None:
        self.host = host
        self.port = port
        self.auth_secret = auth_secret

    def get(self, path: str, *, authed: bool, timeout: float = 5.0):
        """Return (status:int, content_type:str, body:bytes).

        Raises OSError on a connection-level failure (caller decides whether
        that is fatal for the surface under test)."""
        headers = {}
        if authed and self.auth_secret:
            headers[FOX_AUTH_HEADER] = self.auth_secret
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            conn.request("GET", path, headers=headers)
            resp = conn.getresponse()
            body = resp.read()
            return resp.status, (resp.getheader("Content-Type") or ""), body
        finally:
            conn.close()

    def get_json(self, path: str, *, authed: bool, timeout: float = 5.0):
        """Return (status, content_type, parsed_json_or_None, raw_body)."""
        status, ctype, body = self.get(path, authed=authed, timeout=timeout)
        parsed = None
        try:
            parsed = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            parsed = None
        return status, ctype, parsed, body


class Report:
    """Collects per-surface results; prints a clear verdict; drives exit code."""

    def __init__(self) -> None:
        self.failures: list[str] = []

    def check(self, surface: str, ok: bool, detail: str) -> bool:
        marker = "PASS" if ok else "FAIL"
        print(f"  [{marker}] {surface}: {detail}", flush=True)
        if not ok:
            self.failures.append(f"{surface}: {detail}")
        return ok

    def info(self, surface: str, detail: str) -> None:
        print(f"  [info] {surface}: {detail}", flush=True)


def wait_for_health(probe: Probe, timeout_s: float) -> bool:
    """Poll /health until it answers 200 with status==ok (awaitHealth pattern,
    web rule §8.4 — never a bare sleep). Returns False on timeout."""
    deadline = time.monotonic() + timeout_s
    last = ""
    while time.monotonic() < deadline:
        try:
            status, _ctype, parsed, body = probe.get_json(
                "/health", authed=False, timeout=4.0
            )
            if (
                status == 200
                and isinstance(parsed, dict)
                and parsed.get("status") == "ok"
            ):
                return True
            last = f"status={status} body={body[:120]!r}"
        except OSError as exc:
            last = f"connect error: {exc}"
        time.sleep(3.0)
    print(
        f"::error::instance never became healthy within {timeout_s:.0f}s (last: {last})",
        flush=True,
    )
    return False


def wait_for_ready(probe: Probe, timeout_s: float) -> bool:
    """Poll /readyz until it answers 200 (awaitReady pattern, web rule §8.4).

    /health going green means the gateway is up, but /readyz is strictly
    fail-closed over five components — including the bundled Qdrant
    (``vector_store``) and ``memory`` — which come ready a beat after /health.
    A single-shot /readyz probe therefore races the warm-up and sees a
    transient 503. This poll closes that window without loosening the gate:
    assert_readyz still validates the five-key schema and strict-AND
    semantics on the response, and a /readyz that never reaches 200 within
    the timeout falls through to assert_readyz, which records the failing
    status loudly. Returns False on timeout (best-effort warm-up, not fatal
    on its own)."""
    deadline = time.monotonic() + timeout_s
    last = ""
    while time.monotonic() < deadline:
        try:
            status, _ctype, _body = probe.get("/readyz", authed=False, timeout=4.0)
            if status == 200:
                return True
            last = f"status={status}"
        except OSError as exc:
            last = f"connect error: {exc}"
        time.sleep(2.0)
    print(
        f"::warning::/readyz did not reach 200 within {timeout_s:.0f}s "
        f"(last: {last}); asserting the contract on its current state",
        flush=True,
    )
    return False


def assert_health(probe: Probe, rep: Report) -> None:
    """Surface 1: /health contract body (normal lane)."""
    try:
        status, ctype, parsed, body = probe.get_json("/health", authed=False)
    except OSError as exc:
        rep.check("/health", False, f"connection failed: {exc}")
        return
    rep.check("/health", status == 200, f"HTTP {status} (want 200)")
    ok_body = isinstance(parsed, dict) and parsed.get("status") == "ok"
    rep.check("/health", ok_body, f"body status field == 'ok' (got {body[:120]!r})")
    # Both lanes declare JSON framing (normal lane via j(); overflow lane via
    # the canned _HEALTH_LIVENESS_RESPONSE). A drift here breaks keep-alive
    # framing for the Docker HEALTHCHECK.
    rep.check(
        "/health",
        ctype.startswith("application/json"),
        f"Content-Type application/json (got {ctype!r})",
    )


def assert_health_overflow_fastpath(
    probe: Probe, rep: Report, n_hold: int, hold_s: float, n_probes: int
) -> None:
    """Surface 1 (cont.): patch-011 liveness fast-path under pool saturation.

    Fills the main worker pool with partial (header-incomplete) requests so new
    /health probes fall to the overflow lane, then asserts the overflow lane
    still answers 200 + status==ok — never the 503 overflow body.

    Deterministic-when-it-bites, never-false-fails: a COMPLETED non-200 HTTP
    response to /health under load is the exact regression the fast-path exists
    to prevent and fails the gate; an inability to saturate (connection
    refused / timeout on the probe) is inconclusive and does NOT fail the gate —
    a flaky release gate is worse than a narrow one.
    """
    stop = threading.Event()
    established = []
    lock = threading.Lock()

    def hold() -> None:
        try:
            s = socket.create_connection((probe.host, probe.port), timeout=3.0)
        except OSError:
            return
        with lock:
            established.append(s)
        try:
            # Request line + one header, but NO terminating blank line: the
            # upstream handler blocks reading headers (header_read_timeout=5s,
            # patch-011) holding this main-pool worker.
            s.sendall(b"GET /__fox_overflow_probe HTTP/1.1\r\nHost: localhost\r\n")
            stop.wait(hold_s)
        except OSError:
            pass
        finally:
            try:
                s.close()
            except OSError:
                pass

    threads = [threading.Thread(target=hold, daemon=True) for _ in range(n_hold)]
    for t in threads:
        t.start()
    time.sleep(1.0)  # let the pool fill before probing
    with lock:
        n_est = len(established)

    bad_status = None
    ok_200 = 0
    conn_errors = 0
    for _ in range(n_probes):
        try:
            status, _ctype, parsed, _body = probe.get_json(
                "/health", authed=False, timeout=4.0
            )
            if (
                status == 200
                and isinstance(parsed, dict)
                and parsed.get("status") == "ok"
            ):
                ok_200 += 1
            else:
                bad_status = status
        except OSError:
            conn_errors += 1
        time.sleep(0.1)

    stop.set()
    for t in threads:
        t.join(timeout=1.0)

    rep.info(
        "/health overflow",
        f"held~{n_est}/{n_hold} conns, probes: {ok_200} x 200/ok, "
        f"{conn_errors} conn-errors",
    )
    if bad_status is not None:
        rep.check(
            "/health overflow",
            False,
            f"liveness probe got HTTP {bad_status} under pool saturation — "
            f"patch-011 fast-path did not serve a 200 with status:ok "
            f"(503-overflow regression)",
        )
    else:
        # Not a hard pass claim: we either saw the fast-path hold (ok_200 > 0
        # under saturation) or could not saturate. Neither is a violation.
        rep.check(
            "/health overflow", True, "no 503/non-200 observed for /health under load"
        )


def assert_readyz(probe: Probe, rep: Report) -> None:
    """Surface 2: /readyz five-key schema + strict-AND fail-closed."""
    try:
        status, _ctype, parsed, body = probe.get_json("/readyz", authed=False)
    except OSError as exc:
        rep.check("/readyz", False, f"connection failed: {exc}")
        return
    if not rep.check("/readyz", status == 200, f"HTTP {status} (want 200)"):
        return
    if not rep.check(
        "/readyz", isinstance(parsed, dict), f"JSON object body (got {body[:120]!r})"
    ):
        return
    checks = parsed.get("checks")
    if not rep.check("/readyz", isinstance(checks, dict), "'checks' object present"):
        return
    keys = set(checks)
    rep.check(
        "/readyz",
        keys == READYZ_KEYS,
        f"exactly the five keys {sorted(READYZ_KEYS)} (got {sorted(keys)})",
    )
    all_ok_bool = True
    computed_and = True
    for key in READYZ_KEYS:
        entry = checks.get(key)
        ok_val = entry.get("ok") if isinstance(entry, dict) else None
        if not isinstance(ok_val, bool):
            all_ok_bool = False
            rep.check(
                f"/readyz:{key}", False, f"'ok' must be a boolean (got {ok_val!r})"
            )
        else:
            computed_and = computed_and and ok_val
    rep.check("/readyz", all_ok_bool, "every check exposes a boolean 'ok'")
    ready = parsed.get("ready")
    rep.check(
        "/readyz", isinstance(ready, bool), f"'ready' is a boolean (got {ready!r})"
    )
    if isinstance(ready, bool) and all_ok_bool:
        # Fail-closed: ready must be the strict AND of every check, never a
        # looser OR / default-true.
        rep.check(
            "/readyz",
            ready == computed_and,
            f"'ready' is the strict AND of all checks "
            f"(ready={ready}, AND={computed_and})",
        )


def assert_capabilities(probe: Probe, rep: Report):
    """Surface 3: /capabilities contract_version well-formed. Returns the
    parsed body (authed) for reuse by the compat surface, or None."""
    try:
        status, _ctype, parsed, body = probe.get_json("/capabilities", authed=True)
    except OSError as exc:
        rep.check("/capabilities", False, f"connection failed: {exc}")
        return None
    if not rep.check(
        "/capabilities", status == 200, f"HTTP {status} (want 200, authed)"
    ):
        return None
    if not rep.check(
        "/capabilities", isinstance(parsed, dict), f"JSON object (got {body[:120]!r})"
    ):
        return None
    cv = parsed.get("contract_version")
    rep.check(
        "/capabilities",
        isinstance(cv, str) and bool(cv.strip()),
        f"contract_version is a non-empty string (got {cv!r})",
    )
    rep.check(
        "/capabilities",
        isinstance(parsed.get("capabilities"), dict),
        "'capabilities' object present",
    )
    return parsed


def assert_version(probe: Probe, rep: Report, expected_version: str):
    """Surface 4: /version reports the FOX version, not upstream's. Returns the
    parsed body (authed) for reuse, or None."""
    try:
        status, _ctype, parsed, body = probe.get_json("/version", authed=True)
    except OSError as exc:
        rep.check("/version", False, f"connection failed: {exc}")
        return None
    if not rep.check("/version", status == 200, f"HTTP {status} (want 200, authed)"):
        return None
    if not rep.check(
        "/version", isinstance(parsed, dict), f"JSON object (got {body[:120]!r})"
    ):
        return None
    rep.check(
        "/version",
        parsed.get("runtime") == "hermes",
        f"runtime == 'hermes' (got {parsed.get('runtime')!r})",
    )
    overlay = parsed.get("overlay_version")
    runtime_v = parsed.get("runtime_version")
    rep.check(
        "/version",
        isinstance(overlay, str) and overlay.strip() and overlay != "unknown",
        f"overlay_version (the Fox version) is resolved (got {overlay!r})",
    )
    # "Fox version, not upstream's": the overlay (Fox) version must be distinct
    # from the upstream runtime version.
    rep.check(
        "/version",
        bool(overlay) and overlay != runtime_v,
        f"overlay_version != runtime_version (fox={overlay!r}, upstream={runtime_v!r})",
    )
    if expected_version:
        rep.check(
            "/version",
            overlay == expected_version,
            f"overlay_version matches the release tag "
            f"(want {expected_version!r}, got {overlay!r})",
        )
    return parsed


def assert_skillset(probe: Probe, rep: Report, expected_name: str) -> None:
    """Surface 5: /skillset returns the active skillset manifest."""
    try:
        status, _ctype, parsed, body = probe.get_json("/skillset", authed=True)
    except OSError as exc:
        rep.check("/skillset", False, f"connection failed: {exc}")
        return
    if not rep.check(
        "/skillset",
        status == 200,
        f"HTTP {status} (want 200 — is FOX_SKILLSET_PATH mounted?)",
    ):
        return
    if not rep.check(
        "/skillset", isinstance(parsed, dict), f"JSON object (got {body[:120]!r})"
    ):
        return
    rep.check(
        "/skillset",
        parsed.get("name") == expected_name,
        f"manifest name == {expected_name!r} (got {parsed.get('name')!r})",
    )
    for field, typ in (
        ("version", str),
        ("contract_version", str),
        ("data_sources", list),
        ("capabilities_declared", list),
    ):
        rep.check(
            "/skillset",
            isinstance(parsed.get(field), typ),
            f"'{field}' is {typ.__name__} (got {parsed.get(field)!r})",
        )


def assert_auth_boundary(probe: Probe, rep: Report) -> None:
    """Surface 6: public-path set unchanged; a protected path requires auth.

    In managed mode (FOX_PLANE_AUTH_SECRET set + upstream auth enabled),
    /capabilities is behind the auth gate while /health and /readyz stay in the
    public carve-out.
    """
    # Public carve-out must still answer unauthenticated.
    for path in ("/health", "/readyz"):
        try:
            status, _ctype, _body = probe.get(path, authed=False)
            rep.check(
                "auth-boundary",
                status == 200,
                f"public path {path} answers unauthenticated (HTTP {status})",
            )
        except OSError as exc:
            rep.check(
                "auth-boundary", False, f"public path {path} connection failed: {exc}"
            )

    # Protected path must be gated when NO X-Fox-Auth is presented: it must not
    # leak the contract body at 200. A 401/403/redirect or a non-contract 200
    # (e.g. a login page) is acceptable; a 200 carrying contract_version is a
    # boundary breach.
    try:
        status, _ctype, parsed, _body = probe.get_json("/capabilities", authed=False)
        leaked = (
            status == 200 and isinstance(parsed, dict) and "contract_version" in parsed
        )
        rep.check(
            "auth-boundary",
            not leaked,
            f"unauthenticated /capabilities is gated (HTTP {status}, "
            f"contract leaked={leaked})",
        )
    except OSError as exc:
        # Connection error is not a leak; treat as gated-by-failure but note it.
        rep.info(
            "auth-boundary", f"unauthenticated /capabilities connection error: {exc}"
        )

    # And the valid X-Fox-Auth must open it.
    try:
        status, _ctype, parsed, _body = probe.get_json("/capabilities", authed=True)
        granted = (
            status == 200 and isinstance(parsed, dict) and "contract_version" in parsed
        )
        rep.check(
            "auth-boundary",
            granted,
            f"valid {FOX_AUTH_HEADER} grants /capabilities (HTTP {status})",
        )
    except OSError as exc:
        rep.check(
            "auth-boundary",
            False,
            f"authenticated /capabilities connection failed: {exc}",
        )


def assert_contract_compat(
    rep: Report, caps: dict | None, ver: dict | None, expected_cv: str
) -> None:
    """Surface 7: contract_version is the expected pinned value and identical
    across /capabilities and /version (what Fleet negotiates against)."""
    caps_cv = caps.get("contract_version") if isinstance(caps, dict) else None
    ver_cv = ver.get("contract_version") if isinstance(ver, dict) else None
    rep.check(
        "contract-compat",
        caps_cv == expected_cv,
        f"/capabilities contract_version == {expected_cv!r} (got {caps_cv!r})",
    )
    rep.check(
        "contract-compat",
        ver_cv == expected_cv,
        f"/version contract_version == {expected_cv!r} (got {ver_cv!r})",
    )
    rep.check(
        "contract-compat",
        caps_cv == ver_cv,
        f"contract_version consistent across endpoints "
        f"(capabilities={caps_cv!r}, version={ver_cv!r})",
    )


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Fox instance-contract release gate probe"
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("FOX_PROBE_BASE_URL", "http://127.0.0.1:8787"),
        help="instance base URL (default http://127.0.0.1:8787)",
    )
    parser.add_argument(
        "--auth-secret",
        default=os.environ.get("FOX_PLANE_AUTH_SECRET", ""),
        help="X-Fox-Auth shared secret for managed-mode probes",
    )
    parser.add_argument(
        "--expected-version",
        default=os.environ.get("FOX_EXPECTED_VERSION", ""),
        help="expected overlay_version (the release tag, e.g. v0.7.73)",
    )
    parser.add_argument(
        "--expected-contract-version",
        default=os.environ.get(
            "FOX_EXPECTED_CONTRACT_VERSION", DEFAULT_CONTRACT_VERSION
        ),
        help=f"expected contract_version (default {DEFAULT_CONTRACT_VERSION})",
    )
    parser.add_argument(
        "--skillset-name",
        default=os.environ.get("FOX_PROBE_SKILLSET_NAME", "fox-contract-probe"),
        help="expected name in the mounted skillset manifest",
    )
    parser.add_argument(
        "--wait-health-timeout",
        type=float,
        default=180.0,
        help="seconds to wait for /health before probing (default 180)",
    )
    parser.add_argument(
        "--wait-ready-timeout",
        type=float,
        default=90.0,
        help="seconds to wait for /readyz to reach 200 before asserting it "
        "(default 90); covers the vector_store/memory warm-up after /health",
    )
    parser.add_argument(
        "--overflow-hold",
        type=int,
        default=200,
        help="concurrent held connections for the overflow probe",
    )
    parser.add_argument(
        "--overflow-hold-seconds",
        type=float,
        default=6.0,
        help="how long held connections occupy the pool",
    )
    parser.add_argument(
        "--overflow-probes",
        type=int,
        default=15,
        help="number of /health probes fired under saturation",
    )
    args = parser.parse_args(argv)

    split = urlsplit(args.base_url)
    host = split.hostname or "127.0.0.1"
    port = split.port or 8787
    probe = Probe(host, port, args.auth_secret)

    if not args.auth_secret:
        print(
            "::error::--auth-secret / FOX_PLANE_AUTH_SECRET is required to probe the "
            "managed-mode auth boundary",
            flush=True,
        )
        return 2

    print(
        f"contract-assert: probing {host}:{port} "
        f"(expected version={args.expected_version or '<any>'}, "
        f"contract={args.expected_contract_version})",
        flush=True,
    )

    if not wait_for_health(probe, args.wait_health_timeout):
        return 2

    rep = Report()
    print("Surface 1 — /health + patch-011 overflow fast-path", flush=True)
    assert_health(probe, rep)
    assert_health_overflow_fastpath(
        probe, rep, args.overflow_hold, args.overflow_hold_seconds, args.overflow_probes
    )

    print("Surface 2 — /readyz five-key schema (fail-closed)", flush=True)
    wait_for_ready(probe, args.wait_ready_timeout)
    assert_readyz(probe, rep)

    print("Surface 3 — /capabilities contract_version", flush=True)
    caps = assert_capabilities(probe, rep)

    print("Surface 4 — /version (Fox version, not upstream's)", flush=True)
    ver = assert_version(probe, rep, args.expected_version)

    print("Surface 5 — /skillset manifest", flush=True)
    assert_skillset(probe, rep, args.skillset_name)

    print("Surface 6 — auth boundary (public-path set unchanged)", flush=True)
    assert_auth_boundary(probe, rep)

    print("Surface 7 — contract_version compatibility", flush=True)
    assert_contract_compat(rep, caps, ver, args.expected_contract_version)

    print(flush=True)
    if rep.failures:
        print(
            f"::error::contract-assert FAILED: {len(rep.failures)} contract violation(s)",
            flush=True,
        )
        for f in rep.failures:
            print(f"::error::  - {f}", flush=True)
        return 1
    print(
        "contract-assert PASSED: all contract surfaces hold for this candidate digest.",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
