"""mem0_oss.on_memory_write metadata-merge (#999, v0.23.6).

Agent v0.23.6's memory framework introspects on_memory_write and passes a
redacted provenance ``metadata`` dict by keyword. The Fox override threads it
into ``mem.add(...)`` merged UNDER Fox's own ``source``/``target`` keys, so a
caller can never overwrite Fox's provenance. Default ``None`` keeps the method
callable from any legacy caller.

Fakes, not mocks (spine §8.3): a hand-rolled memory records the metadata it was
handed; a synchronous Thread shim runs the background write inline so the
assertion is deterministic (no sleep).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Make forks/hermes-agent importable regardless of the caller's PYTHONPATH
# (mem0_oss subclasses agent.memory_provider.MemoryProvider at module load).
_REPO_ROOT = Path(__file__).resolve().parents[3]
_HERMES_AGENT = _REPO_ROOT / "forks" / "hermes-agent"
if _HERMES_AGENT.is_dir() and str(_HERMES_AGENT) not in sys.path:
    sys.path.insert(0, str(_HERMES_AGENT))

pytest.importorskip(
    "agent.memory_provider",
    reason="forks/hermes-agent not importable in this environment",
)
plugin = pytest.importorskip("agent_memory_plugins.mem0_oss")

from agent_memory_plugins.mem0_oss import Mem0OSSMemoryProvider  # noqa: E402


class _FakeMemory:
    """Records the kwargs ``add`` was called with (including metadata)."""

    def __init__(self):
        self.add_calls = []

    def add(self, messages, user_id, infer, metadata=None):
        self.add_calls.append(
            {"messages": messages, "user_id": user_id, "metadata": metadata}
        )


class _SyncThread:
    """Run the target inline so on_memory_write's background write is
    deterministic — no wall-clock sleep."""

    def __init__(self, target=None, daemon=None, name=None):
        self._target = target

    def start(self):
        if self._target is not None:
            self._target()


@pytest.fixture
def provider(monkeypatch):
    p = Mem0OSSMemoryProvider()
    fake = _FakeMemory()
    p._get_memory = lambda: fake
    p._user_id = "hermes-user"
    p.is_available = lambda: True
    monkeypatch.setattr(plugin.threading, "Thread", _SyncThread)
    return p, fake


def test_caller_metadata_never_overwrites_fox_source_target(provider):
    p, fake = provider
    p.on_memory_write(
        "add",
        "mytarget",
        "a fact",
        metadata={"source": "EVIL", "target": "EVIL", "old_text": "prev"},
    )
    assert len(fake.add_calls) == 1
    md = fake.add_calls[0]["metadata"]
    assert md["source"] == "hermes_memory_tool"  # Fox wins
    assert md["target"] == "mytarget"  # Fox wins (the arg, not the caller's EVIL)
    assert md["old_text"] == "prev"  # caller's non-conflicting key preserved


def test_legacy_call_without_metadata_still_sets_fox_keys(provider):
    p, fake = provider
    p.on_memory_write("add", "t2", "another fact")  # no metadata kwarg
    md = fake.add_calls[0]["metadata"]
    assert md == {"source": "hermes_memory_tool", "target": "t2"}
