"""Physical visible-surface state, fencing records, and watchdog rules."""

from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol

from ....contracts.availability import WebRuntimePackageInfo
from ....contracts.session import WebSessionInfo
from ....native.abi import NativeTeardownStatus
from ....native.platforms import NativeBridgePlatform

_DRAIN_SOFT_REQUERY_SECONDS = 2.0
_DRAIN_REQUERY_INTERVAL_SECONDS = 1.0
_DRAIN_HARD_NO_PROGRESS_SECONDS = 8.0
_DRAIN_HARD_REQUERY_COUNT = 2
_DRAIN_HARD_ELIGIBLE_ATTEMPTS = 3


class PhysicalSurfaceState(Enum):
    FREE = "free"
    PREPARING = "preparing"
    ACTIVE = "active"
    DRAINING = "draining"
    QUARANTINED = "quarantined"


_LEGAL_TRANSITIONS = frozenset(
    {
        (PhysicalSurfaceState.FREE, PhysicalSurfaceState.PREPARING),
        (PhysicalSurfaceState.PREPARING, PhysicalSurfaceState.ACTIVE),
        (PhysicalSurfaceState.PREPARING, PhysicalSurfaceState.DRAINING),
        (PhysicalSurfaceState.ACTIVE, PhysicalSurfaceState.DRAINING),
        (PhysicalSurfaceState.DRAINING, PhysicalSurfaceState.FREE),
        (PhysicalSurfaceState.DRAINING, PhysicalSurfaceState.QUARANTINED),
    }
)


@dataclass(slots=True)
class PhysicalSurfaceGeneration:
    session_id: str
    slot_id: int
    generation: str
    state: PhysicalSurfaceState
    started_monotonic: float
    last_progress_monotonic: float
    helper_close_complete: bool = False
    native_status: NativeTeardownStatus = NativeTeardownStatus.PENDING
    native_stop_requested: bool = False
    requery_count: int = 0
    eligible_cleanup_attempts: int = 0
    last_requery_monotonic: float | None = None
    stop_idle_helper: bool = False


@dataclass(frozen=True, slots=True)
class PhysicalSurfaceDiagnostic:
    session_id: str
    slot_id: int
    generation: str
    final_state: PhysicalSurfaceState
    helper_close_complete: bool
    native_status: NativeTeardownStatus
    elapsed_seconds: float
    requery_count: int
    eligible_cleanup_attempts: int
    message: str


@dataclass(frozen=True, slots=True)
class PendingVisibleOpen:
    session_id: str
    queue_key: tuple[str, str]
    generation: str
    web_root: Path
    layout: NativeBridgePlatform
    runtime_package: WebRuntimePackageInfo
    create_requested_message: str


@dataclass(frozen=True, slots=True)
class PendingSurfaceRebuild:
    session_id: str
    generation: str
    web_root: Path
    layout: NativeBridgePlatform
    runtime_package: WebRuntimePackageInfo
    create_requested_message: str


class AssembleVisibleSurface(Protocol):
    def __call__(
        self,
        session: WebSessionInfo,
        *,
        slot_id: int,
        web_root: Path,
        layout: NativeBridgePlatform,
        runtime_package: WebRuntimePackageInfo,
        create_requested_message: str,
        reset_diagnostics_on_success: bool = False,
    ) -> WebSessionInfo: ...


def new_generation_map() -> dict[str, PhysicalSurfaceGeneration]:
    return {}


def new_pending_queue() -> OrderedDict[tuple[str, str], PendingVisibleOpen]:
    return OrderedDict()


def new_pending_rebuilds() -> dict[str, PendingSurfaceRebuild]:
    return {}


def new_diagnostics() -> deque[PhysicalSurfaceDiagnostic]:
    return deque(maxlen=32)


def transition_physical(generation: PhysicalSurfaceGeneration, target: PhysicalSurfaceState) -> None:
    if generation.state == target:
        return
    if (generation.state, target) not in _LEGAL_TRANSITIONS:
        raise RuntimeError(f"Illegal physical surface transition: {generation.state.value} -> {target.value}")
    generation.state = target


def begin_physical_drain(generation: PhysicalSurfaceGeneration, *, now: float) -> None:
    """Enter teardown once and start watchdog accounting at the drain boundary."""

    if generation.state is PhysicalSurfaceState.DRAINING:
        return
    transition_physical(generation, PhysicalSurfaceState.DRAINING)
    generation.started_monotonic = now
    generation.last_progress_monotonic = now
    generation.requery_count = 0
    generation.eligible_cleanup_attempts = 0
    generation.last_requery_monotonic = None


def drain_watchdog_expired(
    generation: PhysicalSurfaceGeneration,
    *,
    now: float,
    valid_gpu_context: bool,
) -> bool:
    since_start = now - generation.started_monotonic
    last_requery = generation.last_requery_monotonic
    if since_start >= _DRAIN_SOFT_REQUERY_SECONDS and (
        last_requery is None or now - last_requery >= _DRAIN_REQUERY_INTERVAL_SECONDS
    ):
        generation.requery_count += 1
        generation.last_requery_monotonic = now
        if generation.native_status is not NativeTeardownStatus.PENDING or valid_gpu_context:
            generation.eligible_cleanup_attempts += 1
    return (
        now - generation.last_progress_monotonic >= _DRAIN_HARD_NO_PROGRESS_SECONDS
        and generation.requery_count >= _DRAIN_HARD_REQUERY_COUNT
        and generation.eligible_cleanup_attempts >= _DRAIN_HARD_ELIGIBLE_ATTEMPTS
    )


def physical_diagnostic(
    generation: PhysicalSurfaceGeneration,
    *,
    now: float,
    message: str,
) -> PhysicalSurfaceDiagnostic:
    return PhysicalSurfaceDiagnostic(
        session_id=generation.session_id,
        slot_id=generation.slot_id,
        generation=generation.generation,
        final_state=generation.state,
        helper_close_complete=generation.helper_close_complete,
        native_status=generation.native_status,
        elapsed_seconds=max(0.0, now - generation.started_monotonic),
        requery_count=generation.requery_count,
        eligible_cleanup_attempts=generation.eligible_cleanup_attempts,
        message=message,
    )


def terminal_physical_message(
    generation: PhysicalSurfaceGeneration,
    *,
    now: float,
    remaining_slots: int,
    message: str,
) -> str:
    elapsed = max(0.0, now - generation.started_monotonic)
    return (
        f"{message} slot={generation.slot_id}; generation={generation.generation}; "
        f"helper_closed={generation.helper_close_complete}; "
        f"native={generation.native_status.name.lower()}; waited={elapsed:.3f}s; "
        f"rechecks={generation.requery_count}; "
        f"eligible_cleanup_attempts={generation.eligible_cleanup_attempts}; "
        f"remaining_slots={remaining_slots}."
    )


__all__ = [
    "AssembleVisibleSurface",
    "PendingSurfaceRebuild",
    "PendingVisibleOpen",
    "PhysicalSurfaceDiagnostic",
    "PhysicalSurfaceGeneration",
    "PhysicalSurfaceState",
    "begin_physical_drain",
    "drain_watchdog_expired",
    "new_diagnostics",
    "new_generation_map",
    "new_pending_queue",
    "new_pending_rebuilds",
    "physical_diagnostic",
    "terminal_physical_message",
    "transition_physical",
]
