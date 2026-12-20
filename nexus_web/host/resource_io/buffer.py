"""Pre-subscription import buffer: hold import event payloads for one document.

A page that has not subscribed to ``nexus.external_files.import`` yet would
otherwise lose an import outright. This registry holds the already-prepared
event payload for a short window; ``host/input/external_files.py`` flushes it when
the document subscribes. This module owns the buffer storage, cap, TTL, and
expiry diagnostics.

Main-thread-confined like the rest of Resource IO: a plain in-process dict,
no lock, no background timer. TTL is stored as an absolute
``expires_at_unix``; expired batches are dropped opportunistically while
buffering or flushing, never on a timer.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import cast

from ...contracts.json import JSONValue
from ...contracts.session import WebSessionInfo
from ...contracts.thread_affinity import assert_main_thread
from ...identity.resolution import shared_namespace
from ...sharing import get_or_create_owned_state
from .diagnostics import record_import_stage
from .operations import ResourceOperationBinding

_HOST_NAMESPACE = shared_namespace("host")
_IMPORT_BUFFER_REGISTRY_NAME = "resource_import_buffer"

IMPORT_BUFFER_MAX_BATCHES: int = 8
IMPORT_BUFFER_TTL_SECONDS: float = 30.0


@dataclass(frozen=True, slots=True)
class BufferOutcome:
    """Result of one ``buffer_import`` call."""

    buffered: bool


@dataclass(frozen=True, slots=True)
class _BufferedBatch:
    """Internal bookkeeping record; never exposed outside this module."""

    payload: JSONValue
    expires_at_unix: float


def _new_batches() -> dict[ResourceOperationBinding, list[_BufferedBatch]]:
    return {}


@dataclass(slots=True)
class ImportBufferRegistry:
    """Process-shared registry of pre-subscription import payload batches."""

    clock: Callable[[], float] = field(default=time.time)
    _batches: dict[ResourceOperationBinding, list[_BufferedBatch]] = field(default_factory=_new_batches)

    def buffer_import(
        self,
        *,
        binding: ResourceOperationBinding,
        payload: JSONValue,
        now: float | None = None,
    ) -> BufferOutcome:
        """Append one batch for later flush; reject once 8 batches are pending."""

        assert_main_thread("ImportBufferRegistry", "buffer_import")
        current = self._resolve_now(now)
        batches = self._batches.setdefault(binding, [])
        _purge_expired(batches, now=current)
        if len(batches) >= IMPORT_BUFFER_MAX_BATCHES:
            record_import_stage(trace_id=_trace_id(payload), stage="failed", detail="import_buffer_full")
            return BufferOutcome(buffered=False)
        batches.append(_BufferedBatch(payload=payload, expires_at_unix=current + IMPORT_BUFFER_TTL_SECONDS))
        return BufferOutcome(buffered=True)

    def flush_imports(self, *, binding: ResourceOperationBinding, now: float | None = None) -> tuple[JSONValue, ...]:
        """Pop and return every still-live batch for one document, in order."""

        assert_main_thread("ImportBufferRegistry", "flush_imports")
        current = self._resolve_now(now)
        batches = self._batches.pop(binding, [])
        _purge_expired(batches, now=current)
        return tuple(batch.payload for batch in batches)

    def discard_session(self, *, session: WebSessionInfo) -> int:
        """Drop every pending batch owned by one session without flushing it."""

        assert_main_thread("ImportBufferRegistry", "discard_session")
        removed = 0
        for binding in tuple(self._batches):
            if (
                binding.plugin_id == session.plugin_id
                and binding.client_key == session.client_key
                and binding.session_id == session.session_id
            ):
                removed += len(self._batches.pop(binding, []))
        return removed

    def _resolve_now(self, now: float | None) -> float:
        return self.clock() if now is None else now


def _purge_expired(batches: list[_BufferedBatch], *, now: float) -> int:
    """Remove and diagnose expired batches from ``batches`` in place."""

    live: list[_BufferedBatch] = []
    purged = 0
    for batch in batches:
        if batch.expires_at_unix > now:
            live.append(batch)
            continue
        record_import_stage(trace_id=_trace_id(batch.payload), stage="failed", detail="import_buffer_expired")
        purged += 1
    if purged:
        batches[:] = live
    return purged


def _trace_id(payload: JSONValue) -> str:
    if isinstance(payload, dict):
        import_id = payload.get("importId")
        if isinstance(import_id, str) and import_id:
            return import_id
    return "unknown"


def get_import_buffer_registry() -> ImportBufferRegistry:
    """Return the process-shared import buffer registry."""

    raw = cast(
        object,
        get_or_create_owned_state(
            namespace=_HOST_NAMESPACE,
            name=_IMPORT_BUFFER_REGISTRY_NAME,
            state_kind="host.resource_io.import_buffer",
            state_abi=1,
            factory=ImportBufferRegistry,
        ),
    )
    if isinstance(raw, ImportBufferRegistry):
        return raw
    raise RuntimeError("Nexus Web import buffer registry slot is invalid.")


__all__ = [
    "IMPORT_BUFFER_MAX_BATCHES",
    "IMPORT_BUFFER_TTL_SECONDS",
    "BufferOutcome",
    "ImportBufferRegistry",
    "get_import_buffer_registry",
]
