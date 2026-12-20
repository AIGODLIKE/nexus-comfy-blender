"""Resource IO diagnostics trace: developer-facing only, never lifecycle-controlling.

Records a short, bounded history of import/save progress per ``trace_id`` so a
plugin author can answer "why did my import never show up" without any of
this data feeding back into resource lifecycle decisions -- receipt release
and expiry cleanup are owned by ``receipts.py`` / ``runtime/webui/resource/import_lease.py``.

A single process-wide ring buffer (bounded, oldest dropped first) backs both
import and save traces; this module is main-thread-confined like the rest of
Resource IO, so the ring buffer is a plain ``collections.deque``, no lock.

A completed receipt is the terminal user-visible outcome. "Inserted at the
viewport center" is recorded as ``fallback_applied`` with a
``fallbackReason`` detail instead of a separate confirmation state.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, cast

from ...contracts.thread_affinity import assert_main_thread
from ...identity.resolution import shared_namespace
from ...sharing import get_or_create_owned_state

_HOST_NAMESPACE = shared_namespace("host")
_DIAGNOSTICS_REGISTRY_NAME = "resource_io_diagnostics"

# Keep enough recent history to debug a live session without growing unbounded
# over a long Blender run.
DIAGNOSTICS_RING_BUFFER_CAPACITY: int = 256

ImportStage = Literal[
    "host_targeted",
    "host_accepted",
    "host_delivered",
    "page_received",
    "adapter_selected",
    "adapter_inserted",
    "fallback_applied",
    "failed",
]


@dataclass(frozen=True, slots=True)
class ImportStageEntry:
    """One recorded stage transition for an import trace."""

    stage: ImportStage
    detail: str | None
    recorded_at_unix: float


@dataclass(frozen=True, slots=True)
class ImportTrace:
    """Developer-facing summary of one import's recorded progress."""

    trace_id: str
    stages: tuple[ImportStageEntry, ...]


@dataclass(frozen=True, slots=True)
class SaveStageEntry:
    """One recorded stage transition for a save trace."""

    stage: str
    detail: str | None
    recorded_at_unix: float


@dataclass(frozen=True, slots=True)
class SaveTrace:
    """Developer-facing summary of one save commit's recorded progress."""

    trace_id: str
    stages: tuple[SaveStageEntry, ...]


@dataclass(frozen=True, slots=True)
class _DiagnosticsEvent:
    """Internal ring-buffer entry; never exposed outside this module."""

    kind: Literal["import", "save"]
    trace_id: str
    stage: str
    detail: str | None
    recorded_at_unix: float


def _new_events() -> deque[_DiagnosticsEvent]:
    return deque(maxlen=DIAGNOSTICS_RING_BUFFER_CAPACITY)


@dataclass(slots=True)
class ResourceIODiagnosticsRegistry:
    """Process-shared, capacity-bounded Resource IO diagnostics trace."""

    clock: Callable[[], float] = field(default=time.time)
    _events: deque[_DiagnosticsEvent] = field(default_factory=_new_events)

    def record_import_stage(self, *, trace_id: str, stage: ImportStage, detail: str | None = None) -> None:
        """Append one import stage event; oldest event is dropped once the buffer is full."""

        assert_main_thread("ResourceIODiagnosticsRegistry", "record_import_stage")
        self._events.append(
            _DiagnosticsEvent(
                kind="import", trace_id=trace_id, stage=stage, detail=detail, recorded_at_unix=self.clock()
            )
        )

    def record_save_stage(self, *, trace_id: str, stage: str, detail: str | None = None) -> None:
        """Append one save stage event; oldest event is dropped once the buffer is full."""

        assert_main_thread("ResourceIODiagnosticsRegistry", "record_save_stage")
        self._events.append(
            _DiagnosticsEvent(kind="save", trace_id=trace_id, stage=stage, detail=detail, recorded_at_unix=self.clock())
        )

    def import_summary(self, *, trace_id: str) -> ImportTrace | None:
        """Return the recorded import stages for ``trace_id``, or ``None`` if unknown."""

        stages = tuple(
            ImportStageEntry(
                stage=cast(ImportStage, event.stage),
                detail=event.detail,
                recorded_at_unix=event.recorded_at_unix,
            )
            for event in self._events
            if event.kind == "import" and event.trace_id == trace_id
        )
        if not stages:
            return None
        return ImportTrace(trace_id=trace_id, stages=stages)

    def save_summary(self, *, trace_id: str) -> SaveTrace | None:
        """Return the recorded save stages for ``trace_id``, or ``None`` if unknown."""

        stages = tuple(
            SaveStageEntry(stage=event.stage, detail=event.detail, recorded_at_unix=event.recorded_at_unix)
            for event in self._events
            if event.kind == "save" and event.trace_id == trace_id
        )
        if not stages:
            return None
        return SaveTrace(trace_id=trace_id, stages=stages)


def get_resource_io_diagnostics_registry() -> ResourceIODiagnosticsRegistry:
    """Return the process-shared Resource IO diagnostics registry."""

    raw = cast(
        object,
        get_or_create_owned_state(
            namespace=_HOST_NAMESPACE,
            name=_DIAGNOSTICS_REGISTRY_NAME,
            state_kind="host.resource_io.diagnostics",
            state_abi=1,
            factory=ResourceIODiagnosticsRegistry,
        ),
    )
    if isinstance(raw, ResourceIODiagnosticsRegistry):
        return raw
    raise RuntimeError("Nexus Web resource IO diagnostics registry slot is invalid.")


def record_import_stage(*, trace_id: str, stage: ImportStage, detail: str | None = None) -> None:
    """Convenience wrapper recording onto the process-shared diagnostics registry."""

    get_resource_io_diagnostics_registry().record_import_stage(trace_id=trace_id, stage=stage, detail=detail)


def import_summary(*, trace_id: str) -> ImportTrace | None:
    """Convenience wrapper reading from the process-shared diagnostics registry."""

    return get_resource_io_diagnostics_registry().import_summary(trace_id=trace_id)


__all__ = [
    "DIAGNOSTICS_RING_BUFFER_CAPACITY",
    "ImportStage",
    "ImportStageEntry",
    "ImportTrace",
    "ResourceIODiagnosticsRegistry",
    "SaveStageEntry",
    "SaveTrace",
    "get_resource_io_diagnostics_registry",
    "import_summary",
    "record_import_stage",
]
