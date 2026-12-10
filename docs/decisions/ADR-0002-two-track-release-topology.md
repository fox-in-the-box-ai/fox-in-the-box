# ADR-0002 — Two-track Hermes upgrade release topology

- Status: **Accepted** (founder confirmed topology + cadence on 2026-12-07)
- Date: 2026-12-07
- Tracking: epic #987 (webui / Track A), epic #988 (agent / Track B)

## Context

The webui upgrade (`v0.52.113 → v0.52.763`) and the agent upgrade (ADR-0001) have completely different risk profiles. The webui bump is a redesign-grade overlay re-anchor with **zero dependency churn** (`requirements.txt` byte-identical). The agent bump is a platform migration that cannot install on the current container. Combining them would violate the one-large-change-per-release rule and be both unreviewable and un-buildable.

## Decision

- **Two separate tracks, never one PR.** Track A (webui) ships first; Track B (agent) is a separate epic.
- **Track A ships as a tagged `v0.7.73`** via the Flow A two-PR pattern (code PR, then release-mechanics PR), **not** an Option-B container-only bump. Only the tag path runs the blocking Trivy release-gate (on the released digest) and rebuilds the `.deb`/apt channel; this release carries a secret-leak-class redesign (patch 010) and a boot-break re-anchor (config cache eviction), so it warrants the real release gate and real artifacts.
- **Version mapping (founder O4, 2026-12-07):** the standing "stay on v0.7.x until the backlog clears" rule is **lifted for this program** because it is a larger upgrade. Track A (webui) ships as **v0.7.73** — it is additive and non-breaking, so a minor is semantically honest. **v0.8.0 is reserved for the agent track** (Track B), the genuinely larger, breaking-class change (memory re-ownership + agent runtime). This spends the founder's "happy to do 8" where the magnitude actually is.
- **Validate e2e against the candidate image, not `:stable`.** The PR Playwright gate historically ran against `:stable` (the pre-upgrade webui); this is the mechanism that shipped a prior regression undetected across six releases.
- **The memory hard-gate smoke does not apply to Track A** (webui does not touch the memory subsystem); it is mandatory for Track B.

## Consequences

- Clean bisect boundary and incident isolation between the two upgrades.
- The highest-leverage test-trust fix (candidate-image e2e) lands before the Track A code PR.
- Track B does not start mutating work until v0.7.73 has tagged and soaked 48 hours.

## Alternatives rejected

- **One `bump(upstream):` PR for both:** un-buildable (agent can't install) and unreviewable.
- **Option-B container-only ship for Track A:** no vulnerability gating and skips the `.deb`/apt rebuild, stranding bare-metal users.
