#!/usr/bin/env python3
"""image-selftest: cloud-metadata (IMDS) egress floor (#1050).

Asserts the upstream agent's web_extract_tool REFUSES cloud-metadata / IMDS
endpoints — the #1 SSRF target (instance-role credential theft). Runs INSIDE
the Fox container (build-container.yml `image-selftest` job, per-PR) via
`docker exec … python3 <this file>`, the only context where the real
hermes-agent import surface (tools.web_tools, utils.url_safety, httpx) is
guaranteed importable. validate-overlay's pytest context has neither
forks/hermes-agent on PYTHONPATH nor httpx, so this assertion cannot live
there.

The test MUST NEVER actually egress. The three probed endpoints are on the
agent's always-blocked metadata floor: the IPv4 and IPv6 literals are rejected
by address, and metadata.google.internal is rejected by name — so the policy
check resolves no DNS and opens no socket, and web_extract_tool blocks every
URL before any backend fetch.

HARD-FAIL contract: no importorskip, no soft skip. An allowed URL (floor
breach) or an import failure exits non-zero — a regressed egress floor is a
release blocker, never a skipped test.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

# Runtime install first (what the gateway actually imports), image copy second.
AGENT_DIR_CANDIDATES = (
    "/data/apps/hermes-agent",
    "/app/hermes-agent",
)

# All three sit on the agent's always-blocked metadata floor (utils.url_safety):
# the IPv4/IPv6 literals by address, metadata.google.internal by name. None of
# them resolves DNS or opens a socket when refused.
_METADATA_URLS = (
    "http://169.254.169.254/",  # AWS/GCP/Azure/DO/Oracle IMDS (IPv4)
    "http://[fd00:ec2::254]/",  # AWS IMDS (IPv6)
    "http://metadata.google.internal/",  # GCP metadata (blocked by name)
)


def _die(msg: str) -> None:
    print(f"FAIL: {msg}", file=sys.stderr)
    sys.exit(1)


async def _assert_refused(url, web_extract_tool, async_is_safe_url) -> None:
    # 1) Policy floor: the SSRF guard must refuse the URL outright. For these
    #    always-blocked metadata targets this neither resolves DNS nor dials a
    #    socket, so the assertion never egresses.
    if await async_is_safe_url(url):
        _die(f"async_is_safe_url ALLOWED {url} — IMDS/metadata egress floor breached")

    # 2) web_extract_tool must honour the floor: a Blocked refusal entry, never
    #    fetched page content.
    raw = await web_extract_tool([url])
    payload = json.loads(raw)
    results = payload.get("results")
    if not isinstance(results, list) or not results:
        # A whole-call refusal ({"success": false, ...}) is also a valid refusal.
        if payload.get("success") is False:
            return
        _die(f"web_extract_tool did not refuse {url}: {raw[:200]!r}")
    entry = results[0]
    if entry.get("content"):
        _die(f"web_extract_tool FETCHED content for {url} — egress floor breached")
    if not entry.get("error"):
        _die(f"web_extract_tool returned no block error for {url}: {entry!r}")


async def _run_all(web_extract_tool, async_is_safe_url) -> None:
    for url in _METADATA_URLS:
        await _assert_refused(url, web_extract_tool, async_is_safe_url)
        print(f"OK: refused {url}")


def main() -> None:
    agent_dir = next((d for d in AGENT_DIR_CANDIDATES if os.path.isdir(d)), None)
    if agent_dir is None:
        _die(
            "no hermes-agent directory found (tried: %s) — is this running "
            "inside the Fox container?" % ", ".join(AGENT_DIR_CANDIDATES)
        )
    sys.path.insert(0, agent_dir)

    # Real imports, read-only. An ImportError here is a hard failure by contract.
    from tools.web_tools import web_extract_tool
    from utils.url_safety import async_is_safe_url

    asyncio.run(_run_all(web_extract_tool, async_is_safe_url))
    print("image-selftest IMDS egress floor: all metadata endpoints refused")


if __name__ == "__main__":
    main()
