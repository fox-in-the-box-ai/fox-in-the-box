"""Shared overlay helper: enforce that a POST body is a JSON object (#901).

Upstream ``api.helpers.read_body`` advertises ``-> dict``. Its enforcement of
that annotation changed across the pins the overlay has tracked, so this guard
handles both contracts:

* Pre-#7336 (<= v0.52.113): a valid-JSON-but-non-object body (list / bare
  string / number / bool / null) parsed cleanly and was returned verbatim, so
  a handler that dereferenced with ``.get(...)`` crashed with ``AttributeError``
  → HTTP 500.
* Post-#7336 (>= v0.52.763): ``read_body`` RAISES ``ValueError`` on a
  non-object (``'JSON body must be an object'``) or malformed
  (``'Invalid JSON body'``) body. Left unhandled, that raise propagates out of
  every overlay POST handler → HTTP 500 + traceback (the v0.52.763 re-anchor
  regression). Separately, ``read_body`` raises ``ValueError`` for an invalid
  or over-cap (20MB) ``Content-Length`` (``'Invalid Content-Length: …'`` /
  ``'Request body too large …'``) — a deliberate DoS guard that drops the
  socket and must keep dropping.

Those two classes share the bare ``ValueError`` type, and the HTTP-layer
``handler.close_connection`` flag cannot distinguish them: it is set by
``BaseHTTPRequestHandler.parse_request`` from the request's HTTP version /
``Connection`` header (and toggled by upstream ``check_auth_or_close``) BEFORE
the body is read, so it is already ``True`` for any HTTP/1.0 or
``Connection: close`` request — unrelated to body size. The guard therefore
discriminates on ``read_body``'s own error message, which ``read_body`` owns:
the Content-Length / size-cap messages re-raise (socket-drop preserved), every
other ``ValueError`` is a request-shape error and becomes a 400.

The guard belongs here in the Fox overlay layer, NOT in upstream ``read_body``
(vendored, shared by ~10 upstream callers, a merge-conflict anchor on the next
pin bump). Every overlay POST handler routes its body read through
``require_object_body`` so a non-object body yields a uniform, explicit 400
instead of a 500, while the body-size socket-drop is preserved.
"""

# read_body's DoS branches own these message prefixes (helpers.py @ v0.52.763:
# 'Invalid Content-Length: …' lines 2120/2126, 'Request body too large …' line
# 2132). A ValueError whose message starts with one of these must keep dropping
# the socket; any other ValueError is a request-shape error → 400.
_DOS_ERROR_PREFIXES = ("Invalid Content-Length", "Request body too large")


def require_object_body(handler):
    """Read a POST body and enforce it is a JSON object.

    Returns the parsed ``dict`` on success. On a valid-JSON-but-non-object or
    malformed body, writes a clean 400 and returns ``None``; the caller must
    ``return True`` when it gets ``None`` (the response has already been
    written). A body that exceeds the size cap / carries an invalid
    ``Content-Length`` keeps upstream's connection-drop behaviour: that
    ``ValueError`` is re-raised, not turned into a 400.
    """
    from api.helpers import bad, read_body

    try:
        body = read_body(handler)
    except ValueError as exc:
        # Discriminate on the message, NOT on handler.close_connection — that
        # flag is already True for any non-keep-alive request before the body
        # is read, so keying on it would 500 every HTTP/1.0 / Connection: close
        # client on a shape error (the #901 regression this guard closes).
        if str(exc).startswith(_DOS_ERROR_PREFIXES):
            raise
        bad(handler, "Request body must be a JSON object", 400)
        return None
    if not isinstance(body, dict):
        # Defensive: on the pre-#7336 contract read_body returns a non-object
        # verbatim rather than raising. Still emit the uniform 400 so a pin
        # rollback cannot silently reopen the 500.
        bad(handler, "Request body must be a JSON object", 400)
        return None
    return body
