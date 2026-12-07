# ADR-0001 — hermes-agent upgrade is a platform migration, not a version bump

- Status: **Accepted** (founder approved O1, O2 on 2026-12-07 — scoped not emergency; interim CalVer pin now, defer 3.14/uv-Nix)
- Date: 2026-12-07
- Tracking: epic #988 (interim pin), epic #989 (3.14/uv-Nix), #983/#984/#972

## Context

Upgrading hermes-agent from the pinned `v2026.9.21` to upstream's latest `v0.23.6` is not a version bump. Verified against the real `v0.23.6` checkout:

1. Upstream `setup.py` hard-blocks `bdist_wheel`/`sdist` outside a Nix sandbox (`HERMES_NIX_BUILD=1`).
2. Every core runtime dependency is gated `python_version >= '3.14'` (with `[tool.uv] environments=["python_version>='3.14'"]`). On Fox's `python:3.11-slim` container, `pip install -e` resolves the agent's core dependency set to **empty** — the agent cannot import.
3. The `mem0` extra was **removed** upstream — Fox's install target references a now-missing extra, silently dropping the default-on memory stack (the v0.7.60 flagship).
4. The dependency graph resolves only under uv `override-dependencies`, which pip cannot honor (`ResolutionImpossible`).

The Fox agent overlay (gateway shim + runtime monkey-patches) is re-anchorable against v0.23.6, but re-anchoring is necessary-not-sufficient: the agent cannot be functionally installed on the current 3.11 / pip container regardless.

Both open p0 CVEs (#984 fixed at 0.21.1, #972 fixed at 0.23.2) land on the new semver line. Reachability is assessed **low**: Fox binds only the `[anthropic,bedrock,google,mem0]` extras (no messaging/matrix/slack/discord/telegram), and supervisord starts no Bot-Desktop program — so neither vulnerable surface is exercised. This makes the migration a scoped effort, not a security emergency.

## Decision

- **Pin the agent at the last pip-installable CalVer tag** that carries both CVE fixes (identified by the B0 spike, #996), re-own `mem0ai==2.0.10` as a direct fail-loud Fox dependency, and re-anchor the six overlay anchors (epic #988).
- **Defer adopting upstream's Python 3.14 + uv/Nix runtime** to a separate, later epic (#989). uv/Nix as a build system does not fork source (the overlay still projects onto the virgin submodule), so it is invariant-1 compatible, but it is a build-platform migration too large to inline.
- If no pip-installable CalVer tag carries the CVE fixes, overlay-backport the argument-sanitization fix onto the pin rather than forcing the migration.

## Consequences

- Fox stays on a supported, installable agent while the platform migration is scoped and scheduled.
- The "wrap, don't fork" invariant is protected: editing agent source to force a 3.11/pip install is explicitly forbidden.
- The p0 CVE tripwires are closed by human review with written reachability evidence (SCA scanners cannot see application-level advisories), gated on the B0 spike.

## Alternatives rejected

- **Adopt 3.14/uv/Nix now:** too large to inline; would block the security pin behind a multi-week platform migration.
- **Edit agent source to install on 3.11:** forks upstream — violates architecture invariant 1.
