"""DRIFT TRIPWIRE — bind the webui monkey-patch anchors to the REAL pinned upstream.

The other patch tests (test_config_patch, test_streaming_patch, …) exercise the
substitution MECHANISM against synthetic ``_UPSTREAM_*_SOURCE`` stubs. Nothing in
the fast unit lane checks the patches against the REAL pinned
``forks/hermes-webui/api/*.py`` — only ``validate-overlay.sh`` (which tolerates
ImportError) and the ~3-minute container selftest do. This module closes that
gap: as SOURCE TEXT, every ``substitute_function`` ``old`` anchor must appear
EXACTLY ONCE in the TARGET FUNCTION it patches (scoped like production's
``inspect.getsource(getattr(module, function_name)).count(old)``), and every
``_EXPECTED_*_SIG`` constant must match the real ``def`` upstream ships.

**This is a tripwire, not a bug detector.** When a legitimate Option-B upstream
bump changes an anchor region or a function signature, this test is EXPECTED to
fail. That failure is the signal to refresh the anchor / signature constant in
``fox_overlay/webui_patches/<module>.py`` ALONGSIDE the pin bump — it is not a
regression to route around.

Why source-text (not import): ``api.streaming`` / ``api.config`` import
``hermes-agent``, which the unit lane does not put on ``PYTHONPATH``. We read the
files as strings and reconstruct each signature by exec-ing only the extracted
``def`` header in an isolated namespace (mirroring upstream's
``from __future__ import annotations`` state so ``inspect`` renders annotations
exactly as the production ``_check_signature`` sees them) — never importing
``api.*``.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import pathlib
import re
import typing

import pytest

# tests/ -> fox-overlay -> packages -> repo root -> forks/hermes-webui/api
_WEBUI_API = (
    pathlib.Path(__file__).resolve().parents[3] / "forks" / "hermes-webui" / "api"
)

# patch-module name -> (upstream filename it targets, [(signature-constant, def name)]).
# NOTE csrf.py patches ``api/routes.py`` (``from api import routes as _r``), not an
# ``api/csrf.py``. config's get_available_models is DELIBERATELY absent: it is a
# wrap-and-splice target (not a source substitution) and ``def get_available_models``
# appears twice upstream, so neither its anchor nor a once-only signature assert apply.
_MODULES: dict[str, tuple[str, list[tuple[str, str]]]] = {
    "auth": ("auth.py", [("_EXPECTED_CHECK_AUTH_SIG", "check_auth")]),
    "csrf": ("routes.py", [("_EXPECTED_CHECK_CSRF_SIG", "_check_csrf")]),
    "providers": ("providers.py", [("_EXPECTED_GET_PROVIDERS_SIG", "get_providers")]),
    "streaming": (
        "streaming.py",
        [("_EXPECTED_RUN_AGENT_STREAMING_SIG", "_run_agent_streaming")],
    ),
    "config": (
        "config.py",
        [
            ("_EXPECTED_REFRESH_CONFIG_CACHE_SIG", "_refresh_config_cache"),
            ("_EXPECTED_SAVE_SETTINGS_SIG", "save_settings"),
        ],
    ),
}

_FUTURE_IMPORT = "from __future__ import annotations"

# Names that upstream annotations evaluate at def-time in modules that do NOT use
# ``from __future__ import annotations`` (e.g. config's ``Path | None``).
_EXEC_NAMESPACE_SEED = {
    "Path": pathlib.Path,
    "pathlib": pathlib,
    "typing": typing,
    "Any": typing.Any,
    "Optional": typing.Optional,
}


def _patch_module(name: str):
    return importlib.import_module(f"fox_overlay.webui_patches.{name}")


def _extract_anchor_specs(patch_name: str) -> list[tuple[str, str]]:
    """Return every ``(function_name, old)`` substitution spec the patch's ``apply()``
    passes to ``substitute_function`` — read from the patch's OWN source so the test can
    never drift from the anchors the overlay actually installs. Pairing each anchor with
    its call's ``function_name`` lets the drift check scope the count to that target
    function, exactly as production's ``substitute_function`` does.

    A call missing either the ``function_name`` or ``substitutions`` keyword yields no
    specs for that call — there is no invented fallback."""
    tree = ast.parse(inspect.getsource(_patch_module(patch_name)))
    specs: list[tuple[str, str]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and getattr(node.func, "id", None) == "substitute_function"
        ):
            function_name = None
            anchors: list[str] = []
            for kw in node.keywords:
                if kw.arg == "function_name":
                    function_name = ast.literal_eval(kw.value)
                elif kw.arg == "substitutions":
                    for pair in kw.value.elts:
                        anchors.append(ast.literal_eval(pair.elts[0]))
            if function_name is None:
                continue
            for anchor in anchors:
                specs.append((function_name, anchor))
    return specs


def _read_upstream(upstream_filename: str) -> str:
    path = _WEBUI_API / upstream_filename
    if not path.is_file():
        pytest.skip(
            f"forks/hermes-webui/api/{upstream_filename} not present — the "
            f"hermes-webui submodule is not checked out, so the patch anchors "
            f"cannot be verified against real upstream. (Not a pass: run "
            f"`git submodule update --init forks/hermes-webui`.)"
        )
    return path.read_text()


def _target_function_source(file_source: str, fn: str) -> str:
    """Return the source of the module-level `def fn` as production resolves it:
    getattr(module, fn) binds to the LAST top-level def of that name, and
    inspect.getsource returns that def's COMPLETE source lines — each WITH its
    trailing newline. Shadow that exactly so the anchor count is scoped like
    _substitute.substitute_function.

    We slice full physical lines (``lineno``..``end_lineno``, both 1-based and
    inclusive) rather than ``ast.get_source_segment``: the latter drops the final
    line's trailing newline, which would miscount an anchor that ends at the
    function's last line (e.g. config._refresh_config_cache's cache-evict anchor)
    as 0 — a false DRIFT that production's inspect.getsource would never report."""
    tree = ast.parse(file_source)
    target = None
    for node in tree.body:  # module-level only, in order
        if (
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name == fn
        ):
            target = node
    if target is None:
        raise AssertionError(f"no module-level `def {fn}` found in upstream source")
    lines = file_source.splitlines(keepends=True)
    return "".join(lines[target.lineno - 1 : target.end_lineno])


def _extract_def_header(source: str, fn: str) -> str:
    """Return the ``def <fn>(...) -> ...:`` header text (possibly multi-line) for the
    first module-level ``def`` named ``fn``, balancing ()/[]/{} so return annotations
    like ``dict[str, Any]`` don't trip the terminating-colon scan."""
    match = re.search(rf"^def {re.escape(fn)}\(", source, re.M)
    if match is None:
        raise AssertionError(f"no `def {fn}(` found in upstream source")
    depth = 0
    for i in range(match.start(), len(source)):
        ch = source[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == ":" and depth == 0:
            return source[match.start() : i + 1]
    raise AssertionError(f"no terminating colon for `def {fn}` in upstream source")


def _reconstruct_signature(source: str, fn: str) -> str:
    """``str(inspect.signature(fn))`` for upstream's real ``def`` — the exact form the
    production ``_check_signature`` compares against — without importing ``api.*``."""
    header = _extract_def_header(source, fn)
    prelude = _FUTURE_IMPORT + "\n" if _FUTURE_IMPORT in source else ""
    namespace = dict(_EXEC_NAMESPACE_SEED)
    # dont_inherit=True: this test module uses `from __future__ import annotations`,
    # which compile() would otherwise inherit and stringify EVERY annotation. Only
    # upstream's own future-state (the explicit `prelude`) should govern how inspect
    # renders the signature — mirroring the production _check_signature exactly.
    code = compile(
        prelude + header + "\n    pass\n",
        "<upstream-header>",
        "exec",
        dont_inherit=True,
    )
    exec(code, namespace)
    return str(inspect.signature(namespace[fn]))


def _anchor_cases() -> list:
    cases = []
    for name, (upstream, _sigs) in _MODULES.items():
        for idx, (fn, anchor) in enumerate(_extract_anchor_specs(name)):
            cases.append(
                pytest.param(name, upstream, fn, anchor, id=f"{name}-{fn}-anchor{idx}")
            )
    return cases


def _signature_cases() -> list:
    cases = []
    for name, (upstream, sigs) in _MODULES.items():
        for const_name, fn in sigs:
            cases.append(
                pytest.param(name, upstream, const_name, fn, id=f"{name}-{fn}")
            )
    return cases


def test_tripwire_is_armed():
    """Guard against a vacuous green: a renamed ``substitute_function`` or broken
    extraction would silently yield zero cases. Expect 10 anchors (auth 1, csrf 1,
    providers 0 — wrap-only, streaming 3, config 5) and 6 signature constants."""
    assert len(_anchor_cases()) == 10, "anchor extraction produced an unexpected count"
    assert len(_signature_cases()) == 6, (
        "signature extraction produced an unexpected count"
    )


@pytest.mark.parametrize("name, upstream, fn, anchor", _anchor_cases())
def test_substitution_anchor_present_exactly_once(name, upstream, fn, anchor):
    source = _read_upstream(upstream)
    fn_source = _target_function_source(source, fn)
    count = fn_source.count(anchor)
    assert count == 1, (
        f"[DRIFT] {name} patch anchor must appear EXACTLY ONCE in `def {fn}` of "
        f"forks/hermes-webui/api/{upstream} (found {count}) — shadowing the "
        f"per-function invariant substitute_function enforces at boot. If an "
        f"Option-B upstream bump moved this region, refresh the anchor in "
        f"fox_overlay/webui_patches/{name}.py alongside the pin bump.\n"
        f"  anchor: {anchor!r}"
    )


@pytest.mark.parametrize("name, upstream, const_name, fn", _signature_cases())
def test_expected_signature_matches_upstream(name, upstream, const_name, fn):
    source = _read_upstream(upstream)
    expected = getattr(_patch_module(name), const_name)
    actual = _reconstruct_signature(source, fn)
    assert actual == expected, (
        f"[DRIFT] {name}.{const_name} no longer matches upstream `def {fn}` in "
        f"forks/hermes-webui/api/{upstream}. If an Option-B upstream bump changed "
        f"the signature, refresh {const_name} in fox_overlay/webui_patches/{name}.py "
        f"alongside the pin bump.\n  expected: {expected!r}\n  upstream: {actual!r}"
    )
