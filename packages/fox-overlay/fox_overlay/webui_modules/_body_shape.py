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
  or over-cap (20MB) ``Content-Length`` and sets ``handler.close_connection``
  to drop the socket — a deliberate DoS guard that must keep dropping.

The guard belongs here in the Fox overlay layer, NOT in upstream ``read_body``
(vendored, shared by ~10 upstream callers, a merge-conflict anchor on the next
pin bump). Every overlay POST handler routes its body read through
``require_object_body`` so a non-object body yields a uniform, explicit 400
instead of a 500, while the body-size socket-drop is preserved.
"""


def require_object_body(handler):
    """Read a POST body and enforce it is a JSON object.

    Returns the parsed ``dict`` on success. On a valid-JSON-but-non-object or
    malformed body, writes a clean 400 and returns ``None``; the caller must
    ``return True`` when it gets ``None`` (the response has already been
    written). A body that exceeds the size cap / carries an invalid
    ``Content-Length`` keeps upstream's connection-drop behaviour: the
    ``ValueError`` is re-raised, not turned into a 400.
    """
    from api.helpers import bad, read_body

    try:
        body = read_body(handler)
    except ValueError:
        # read_body sets close_connection only on its Content-Length / size-cap
        # branches (the 20MB DoS guard). Those must keep dropping the socket, so
        # re-raise. The non-object / invalid-JSON raises leave close_connection
        # unset — those are the request-shape errors we translate to a 400.
        if getattr(handler, "close_connection", False):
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
