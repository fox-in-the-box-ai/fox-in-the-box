"""Tests for fox_overlay.webui_modules._body_shape.require_object_body (#901).

A valid-JSON-but-non-object body (list / bare string / number / bool / null)
must produce a clean 400 and return None, not be passed through to a handler
that will crash on ``.get(...)``. A JSON object (including the empty ``{}``)
passes through unchanged.
"""

import io
import json
import sys
import types
from pathlib import Path

import pytest


@pytest.fixture
def stub_helpers(monkeypatch):
    """Stub api.helpers with j/bad/read_body fakes that record on the handler.

    read_body is driven per-handler via handler._body so each test can feed a
    specific parsed shape.
    """
    helpers = types.ModuleType("api.helpers")

    def _j(handler, payload, status=200, extra_headers=None):
        handler.responses.append({"status": status, "payload": payload})

    def _bad(handler, msg, status=400):
        _j(handler, {"error": msg}, status=status)

    def _read_body(handler):
        return handler._body

    helpers.j = _j
    helpers.bad = _bad
    helpers.read_body = _read_body

    api = types.ModuleType("api")
    api.helpers = helpers
    monkeypatch.setitem(sys.modules, "api", api)
    monkeypatch.setitem(sys.modules, "api.helpers", helpers)
    yield


class _FakeHandler:
    def __init__(self, body):
        self._body = body
        self.responses = []


def _require(body):
    from fox_overlay.webui_modules._body_shape import require_object_body

    h = _FakeHandler(body)
    return h, require_object_body(h)


@pytest.mark.parametrize(
    "body",
    [
        [1, 2, 3],
        ["x"],
        "astring",
        42,
        3.14,
        True,
        None,
    ],
)
def test_non_object_body_writes_400_and_returns_none(stub_helpers, body):
    h, result = _require(body)
    assert result is None
    assert h.responses[-1]["status"] == 400
    assert h.responses[-1]["payload"] == {"error": "Request body must be a JSON object"}


def test_object_body_passes_through(stub_helpers):
    h, result = _require({"key": "v"})
    assert result == {"key": "v"}
    assert h.responses == []  # no error written


def test_empty_object_body_passes_through(stub_helpers):
    h, result = _require({})
    assert result == {}
    assert h.responses == []


# ── Real v0.52.763 read_body semantics (#901 regression / #987) ──────────────
# The stub-backed tests above feed read_body a parsed shape verbatim, which
# models the PRE-#7336 (v0.52.113) contract. At v0.52.763 upstream read_body
# RAISES on a non-object or malformed body (post-#7336: `if not isinstance(
# parsed, dict): raise ValueError('JSON body must be an object')`), and that
# raise — not an isinstance check — is what reaches require_object_body. The
# tests below drive the guard through the REAL upstream read_body + bad/j (no
# stubbing of upstream internals), so a future pin bump cannot silently reopen
# the non-object-body → HTTP 500 gap the stub path is blind to.

_REPO_ROOT = Path(__file__).resolve().parents[3]
_WEBUI = _REPO_ROOT / "forks" / "hermes-webui"
if str(_WEBUI) not in sys.path:
    sys.path.insert(0, str(_WEBUI))

_SKIP_REASON = "webui api.helpers (v0.52.763) not importable in this environment"


class _RealHandler:
    """BaseHTTPRequestHandler-shaped fake that satisfies the REAL
    api.helpers.read_body + bad/j without stubbing any upstream internals.

    ``read_body`` reads ``headers['Content-Length']`` + ``rfile``; ``j`` writes
    the response body to ``wfile`` and records the status via ``send_response``.
    """

    def __init__(self, raw: bytes, *, content_length=None, close_connection=False):
        self.rfile = io.BytesIO(raw)
        cl = len(raw) if content_length is None else content_length
        self.headers = {"Content-Length": str(cl)}
        self.wfile = io.BytesIO()
        self.status = None
        # BaseHTTPRequestHandler.parse_request sets this from the request's HTTP
        # version / Connection header BEFORE the handler body runs, so a caller
        # can pre-set it to model an HTTP/1.0 or `Connection: close` request.
        self.close_connection = close_connection

    def send_response(self, status):
        self.status = status

    def send_header(self, *args, **kwargs):
        pass

    def end_headers(self):
        pass


def _real_guard():
    """Import the guard against the REAL webui, skipping if deps are absent."""
    pytest.importorskip("api.helpers", reason=_SKIP_REASON)
    from fox_overlay.webui_modules._body_shape import require_object_body

    return require_object_body


@pytest.mark.parametrize(
    "raw",
    [
        b'["x"]',
        b"[1, 2, 3]",
        b"42",
        b"3.14",
        b'"astring"',
        b"true",
        b"null",
    ],
)
def test_real_non_object_body_returns_400(raw):
    """A valid-JSON non-object body makes v0.52.763 read_body raise; the guard
    must translate that to a clean 400, not let it 500."""
    require_object_body = _real_guard()
    h = _RealHandler(raw)
    result = require_object_body(h)
    assert result is None
    assert h.status == 400
    assert json.loads(h.wfile.getvalue()) == {
        "error": "Request body must be a JSON object"
    }
    assert h.close_connection is False  # a shape error does NOT drop the socket


@pytest.mark.parametrize(
    "raw",
    [
        b'["x"]',
        b"42",
        b'"astring"',
        b"null",
        b"{not valid json",
    ],
)
def test_real_shape_error_returns_400_even_when_close_connection_preset(raw):
    """#1015 review regression: ``BaseHTTPRequestHandler.parse_request`` sets
    ``close_connection=True`` for any HTTP/1.0 or ``Connection: close`` request
    BEFORE the handler runs (and upstream ``check_auth_or_close`` toggles it
    too). A guard that re-raised whenever ``close_connection`` is set would 500
    every non-keep-alive client on a shape error — the exact #901 regression.
    The discriminator must key on read_body's own error message, not the HTTP
    flag, so a shape error still yields a 400 regardless of the flag's state."""
    require_object_body = _real_guard()
    h = _RealHandler(raw, close_connection=True)
    result = require_object_body(h)
    assert result is None
    assert h.status == 400
    assert json.loads(h.wfile.getvalue()) == {
        "error": "Request body must be a JSON object"
    }
    # The 400 is written DESPITE the HTTP-layer flag being set; the guard does
    # not key on it, and does not clear it either.
    assert h.close_connection is True


def test_real_invalid_json_body_returns_400():
    """Malformed JSON makes v0.52.763 read_body raise ValueError('Invalid JSON
    body') without setting close_connection; the guard returns 400."""
    require_object_body = _real_guard()
    h = _RealHandler(b"{not valid json")
    result = require_object_body(h)
    assert result is None
    assert h.status == 400
    assert json.loads(h.wfile.getvalue()) == {
        "error": "Request body must be a JSON object"
    }
    assert h.close_connection is False


def test_real_object_body_passes_through():
    require_object_body = _real_guard()
    h = _RealHandler(b'{"key": "v"}')
    result = require_object_body(h)
    assert result == {"key": "v"}
    assert h.status is None  # no error response written


def test_real_empty_body_is_empty_object():
    """Content-Length 0 → read_body returns {}; the guard passes it through."""
    require_object_body = _real_guard()
    h = _RealHandler(b"")
    result = require_object_body(h)
    assert result == {}
    assert h.status is None


def test_real_oversized_content_length_preserves_socket_drop():
    """The 20MB DoS cap: read_body raises AND sets close_connection=True. The
    guard MUST re-raise (keep dropping the socket), NOT convert it to a 400 —
    otherwise the fix would weaken the body-size protection."""
    require_object_body = _real_guard()
    from api.helpers import MAX_BODY_BYTES

    h = _RealHandler(b"{}", content_length=MAX_BODY_BYTES + 1)
    with pytest.raises(ValueError):
        require_object_body(h)
    assert h.close_connection is True
    assert h.status is None  # no 400 body written on the drop path


def test_real_invalid_content_length_preserves_socket_drop():
    """A non-integer Content-Length makes read_body raise AND set
    close_connection=True; the guard re-raises rather than emitting a 400."""
    require_object_body = _real_guard()
    h = _RealHandler(b"{}", content_length="not-a-number")
    with pytest.raises(ValueError):
        require_object_body(h)
    assert h.close_connection is True
    assert h.status is None
