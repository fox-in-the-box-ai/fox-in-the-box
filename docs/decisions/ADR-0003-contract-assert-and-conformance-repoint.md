# ADR-0003 — Producer contract-assert gate + fox-fleet conformance repoint

- Status: **Accepted** (founder approved O3 on 2026-12-07; cross-repo — also to be recorded in fox-private-docs/architecture)
- Date: 2026-12-07
- Tracking: #993 (producer gate), epic #987

## Context

The conformance suite that guards the runtime-agnostic HTTP contract (invariant 5) lives in **fox-fleet** and currently runs against the floating `ghcr.io/fox-in-the-box-ai/cloud:stable` tag, out of the release pipeline. On the tag path, `:stable` advances gated only by Trivy, not by contract — so a contract regression can reach `:stable` and silently feed Fleet. fox-in-the-box must not invoke `fox-control` in its own pipeline (that would invert the one-way dependency `fox-cloud → fox-fleet-enterprise → fox-fleet → fox-in-the-box`).

## Decision

Split the guarantee into a producer gate and a consumer gate:

- **Producer gate (fox-in-the-box `release.yml`):** a new `contract-assert` job between `trivy-release-gate` and `promote-container` (in `promote-container.needs:`). It is a black-box HTTP probe of the candidate **digest** asserting the full instance contract: `/health` (plus the patch-011 liveness fast-path), `/readyz` five-key fail-closed, `/capabilities` `contract_version`, `/api/version` (Fox value, not upstream), `/api/skillset`, and the auth boundary (public-path set unchanged). HTTP-only, Fox-authored, never invokes fox-control → respects invariant 5 and the one-way dependency. It **blocks `:stable`** on failure.
- **Consumer gate (fox-fleet):** repoint conformance from the floating `:stable` to the **immutable `:vX.Y.Z`** tag it intends to adopt, and make "conformance green vs `:vX.Y.Z`" the gate before fox-fleet pins the new Fox image.

## Consequences

- A contract regression can never reach `:stable` (producer gate), and Fleet only ever consumes a conformance-tested immutable tag (consumer gate), eliminating the `:stable` parity-skew risk while satisfying the §19.8 "conformance against the published image" rule.
- Two one-change-per-repo edits, both respecting the dependency direction.

## Fallback

If O3 is deferred for the v0.7.73 release, run fox-fleet conformance manually against `:v0.7.73` before `:stable` is consumed, and land the producer gate as a fast-follow.
