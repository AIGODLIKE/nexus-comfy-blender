"""Preserve Web window ownership across Blender full-area layout swaps."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, cast

from ...identity.resolution import shared_namespace
from ...sharing import get_or_create_owned_state
from ..input.cleanup import WebHostInputDependencies, settle_web_host_record_input
from ..input.pointer.runtime import GatewayWebHostPointerPort
from .registry import WebHostAreaKey, WebWindowRecord, WebWindowRegistry
from .surface_geometry import sync_helper_surface_geometry

if TYPE_CHECKING:
    from ..draw_loop.types import WebHostLoopBackend

_HOST_NAMESPACE = shared_namespace("host")
_AREA_LIFECYCLE_STATE_NAME = "area_lifecycle"
_RecordKey = tuple[str, str]


@dataclass(frozen=True, slots=True)
class WebHostAreaLifecycleSnapshot:
    """One live Area and the editor-content identities attached to it."""

    area_key: WebHostAreaKey
    space_pointers: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class WebHostWindowLifecycleSnapshot:
    """Current full-area state and bindable Areas for one Blender window."""

    window_pointer: int
    fullscreen: bool
    areas: tuple[WebHostAreaLifecycleSnapshot, ...]


def _new_lineages() -> dict[_RecordKey, tuple[int, ...]]:
    return {}


def _new_area_lineages() -> dict[WebHostAreaKey, tuple[int, ...]]:
    return {}


def _new_suspended_records() -> set[_RecordKey]:
    return set()


def _new_record_identities() -> dict[_RecordKey, tuple[str | None, str | None]]:
    return {}


@dataclass(slots=True)
class WebHostAreaLifecycleState:
    """Process-shared Area migration facts for the current host registry."""

    registry: WebWindowRegistry | None = None
    space_pointers_by_area: dict[WebHostAreaKey, tuple[int, ...]] = field(default_factory=_new_area_lineages)
    space_pointers_by_record: dict[_RecordKey, tuple[int, ...]] = field(default_factory=_new_lineages)
    record_identity_by_key: dict[_RecordKey, tuple[str | None, str | None]] = field(
        default_factory=_new_record_identities
    )
    suspended_record_keys: set[_RecordKey] = field(default_factory=_new_suspended_records)
    fullscreen_window_pointers: frozenset[int] = frozenset()
    live_area_keys: frozenset[WebHostAreaKey] = frozenset()


@dataclass(frozen=True, slots=True)
class WebHostAreaLifecycleResult:
    """Result of reconciling host records with one Blender layout snapshot."""

    live_area_keys: frozenset[WebHostAreaKey]
    visible_records: tuple[WebWindowRecord, ...]
    stale_records: tuple[WebWindowRecord, ...]


def get_web_host_area_lifecycle_state() -> WebHostAreaLifecycleState:
    """Return the process-shared Area migration state."""

    raw = cast(
        object,
        get_or_create_owned_state(
            namespace=_HOST_NAMESPACE,
            name=_AREA_LIFECYCLE_STATE_NAME,
            state_kind="host.area_lifecycle",
            state_abi=1,
            factory=WebHostAreaLifecycleState,
        ),
    )
    if isinstance(raw, WebHostAreaLifecycleState):
        return raw
    raise RuntimeError("Nexus Web host Area lifecycle state slot is invalid.")


def reconcile_current_web_host_area_layout(
    *,
    registry: WebWindowRegistry,
    backend: WebHostLoopBackend,
    state: WebHostAreaLifecycleState | None = None,
    input_dependencies: WebHostInputDependencies | None = None,
) -> WebHostAreaLifecycleResult:
    """Reconcile records against the current Blender window layout."""

    return reconcile_web_host_area_layout(
        registry=registry,
        snapshots=backend.list_window_area_lifecycle_snapshots(),
        state=state,
        input_dependencies=input_dependencies,
    )


def reconcile_web_host_area_for_draw(
    *,
    area_key: WebHostAreaKey,
    registry: WebWindowRegistry,
    backend: WebHostLoopBackend,
    state: WebHostAreaLifecycleState | None = None,
) -> WebHostAreaLifecycleResult | None:
    """Reconcile when drawing reveals a new Area or changed editor content."""

    active_state = get_web_host_area_lifecycle_state() if state is None else state
    _bind_state_to_registry(active_state, registry)
    if (
        area_key in active_state.live_area_keys
        and active_state.space_pointers_by_area.get(area_key) == backend.current_context_area_space_pointers()
    ):
        return None
    return reconcile_current_web_host_area_layout(registry=registry, backend=backend, state=active_state)


def reconcile_web_host_area_layout(
    *,
    registry: WebWindowRegistry,
    snapshots: tuple[WebHostWindowLifecycleSnapshot, ...],
    state: WebHostAreaLifecycleState | None = None,
    input_dependencies: WebHostInputDependencies | None = None,
) -> WebHostAreaLifecycleResult:
    """Migrate full-area targets, suspend hidden Areas, and resume on restore."""

    active_state = get_web_host_area_lifecycle_state() if state is None else state
    _bind_state_to_registry(active_state, registry)
    dependencies = WebHostInputDependencies() if input_dependencies is None else input_dependencies
    records = registry.list_records()
    record_keys = {_record_key(record) for record in records}
    _prune_record_state(active_state, record_keys)
    windows = {snapshot.window_pointer: snapshot for snapshot in snapshots}
    areas = {area.area_key: area for snapshot in snapshots for area in snapshot.areas}
    live_area_keys = frozenset(areas)
    fullscreen_windows = frozenset(snapshot.window_pointer for snapshot in snapshots if snapshot.fullscreen)
    previous_fullscreen_windows = active_state.fullscreen_window_pointers
    for record in records:
        _reconcile_record(
            record,
            registry=registry,
            state=active_state,
            dependencies=dependencies,
            windows=windows,
            areas=areas,
            previous_fullscreen_windows=previous_fullscreen_windows,
        )

    active_state.fullscreen_window_pointers = fullscreen_windows
    active_state.live_area_keys = live_area_keys
    active_state.space_pointers_by_area = {key: area.space_pointers for key, area in areas.items()}
    visible_records = tuple(
        record
        for record in registry.list_records()
        if not record.hidden and _record_key(record) not in active_state.suspended_record_keys
    )
    return WebHostAreaLifecycleResult(
        live_area_keys=live_area_keys,
        visible_records=visible_records,
        stale_records=_stale_records(
            registry.list_records(), windows=windows, live_area_keys=live_area_keys, visible_records=visible_records
        ),
    )


def _stale_records(
    records: tuple[WebWindowRecord, ...],
    *,
    windows: dict[int, WebHostWindowLifecycleSnapshot],
    live_area_keys: frozenset[WebHostAreaKey],
    visible_records: tuple[WebWindowRecord, ...],
) -> tuple[WebWindowRecord, ...]:
    """Select records whose native window or visible Area no longer exists."""

    return tuple(
        record
        for record in records
        if record.area_key is not None
        and (
            record.area_key.window_pointer not in windows
            or (record in visible_records and record.area_key not in live_area_keys)
        )
    )


def _reconcile_record(
    record: WebWindowRecord,
    *,
    registry: WebWindowRegistry,
    state: WebHostAreaLifecycleState,
    dependencies: WebHostInputDependencies,
    windows: dict[int, WebHostWindowLifecycleSnapshot],
    areas: dict[WebHostAreaKey, WebHostAreaLifecycleSnapshot],
    previous_fullscreen_windows: frozenset[int],
) -> None:
    key = _record_key(record)
    area_key = record.area_key
    if area_key is None:
        state.suspended_record_keys.discard(key)
        return
    window = windows.get(area_key.window_pointer)
    current_area = areas.get(area_key)
    lineage = _current_record_lineage(record, state=state, window=window, current_area=current_area)
    if window is None:
        state.suspended_record_keys.discard(key)
        return
    if window.fullscreen:
        _reconcile_fullscreen_record(
            record,
            registry=registry,
            state=state,
            dependencies=dependencies,
            window=window,
            current_area=current_area,
            lineage=lineage,
        )
        return
    _reconcile_normal_record(
        record,
        registry=registry,
        state=state,
        dependencies=dependencies,
        window=window,
        areas=areas,
        lineage=lineage,
        restoring=window.window_pointer in previous_fullscreen_windows,
    )


def _reconcile_fullscreen_record(
    record: WebWindowRecord,
    *,
    registry: WebWindowRegistry,
    state: WebHostAreaLifecycleState,
    dependencies: WebHostInputDependencies,
    window: WebHostWindowLifecycleSnapshot,
    current_area: WebHostAreaLifecycleSnapshot | None,
    lineage: tuple[int, ...],
) -> None:
    key = _record_key(record)
    target_area = _matching_area(window, lineage)
    if target_area is None and current_area is not None and not lineage:
        target_area = current_area
    if target_area is None:
        if key not in state.suspended_record_keys:
            _settle_record(record, registry=registry, dependencies=dependencies, preserve_focus=False)
            state.suspended_record_keys.add(key)
        return
    _retarget_record(
        record,
        target_area.area_key,
        registry=registry,
        dependencies=dependencies,
    )
    state.suspended_record_keys.discard(key)


def _reconcile_normal_record(
    record: WebWindowRecord,
    *,
    registry: WebWindowRegistry,
    state: WebHostAreaLifecycleState,
    dependencies: WebHostInputDependencies,
    window: WebHostWindowLifecycleSnapshot,
    areas: dict[WebHostAreaKey, WebHostAreaLifecycleSnapshot],
    lineage: tuple[int, ...],
    restoring: bool,
) -> None:
    updated = record
    if restoring:
        target_area = _matching_area(window, lineage)
        if target_area is not None:
            updated = _retarget_record(
                record,
                target_area.area_key,
                registry=registry,
                dependencies=dependencies,
            )
    key = _record_key(record)
    state.suspended_record_keys.discard(key)
    current_area = None if updated.area_key is None else areas.get(updated.area_key)
    if current_area is not None:
        state.space_pointers_by_record[key] = current_area.space_pointers


def _current_record_lineage(
    record: WebWindowRecord,
    *,
    state: WebHostAreaLifecycleState,
    window: WebHostWindowLifecycleSnapshot | None,
    current_area: WebHostAreaLifecycleSnapshot | None,
) -> tuple[int, ...]:
    key = _record_key(record)
    identity = (record.session_id, record.surface_id)
    if state.record_identity_by_key.get(key) != identity:
        state.space_pointers_by_record.pop(key, None)
        state.record_identity_by_key[key] = identity
    lineage = state.space_pointers_by_record.get(key, ())
    if current_area is None or (lineage and window is not None and window.fullscreen):
        return lineage
    state.space_pointers_by_record[key] = current_area.space_pointers
    return current_area.space_pointers


def visible_web_host_records(
    registry: WebWindowRegistry,
    *,
    state: WebHostAreaLifecycleState | None = None,
) -> tuple[WebWindowRecord, ...]:
    """Return records not hidden by an active full-area layout."""

    active_state = get_web_host_area_lifecycle_state() if state is None else state
    if active_state.registry is not registry:
        return tuple(record for record in registry.list_records() if not record.hidden)
    return tuple(
        record
        for record in registry.list_records()
        if not record.hidden and _record_key(record) not in active_state.suspended_record_keys
    )


def _retarget_record(
    record: WebWindowRecord,
    area_key: WebHostAreaKey,
    *,
    registry: WebWindowRegistry,
    dependencies: WebHostInputDependencies,
) -> WebWindowRecord:
    if record.area_key == area_key:
        return record
    _settle_record(record, registry=registry, dependencies=dependencies, preserve_focus=True)
    updated = registry.update_area_key(plugin_id=record.plugin_id, window_key=record.window_key, area_key=area_key)
    pointer_runtime = dependencies.pointer_runtime or GatewayWebHostPointerPort()
    sync_helper_surface_geometry(pointer_runtime, updated, owner_label="WebHostAreaLifecycle")
    policy = registry.resize_policy(updated)
    if policy is not None and policy.fill_area is True:
        from .fill_layout import schedule_fill_layout_sync

        schedule_fill_layout_sync(updated)
    return updated


def _settle_record(
    record: WebWindowRecord,
    *,
    registry: WebWindowRegistry,
    dependencies: WebHostInputDependencies,
    preserve_focus: bool,
) -> None:
    settle_web_host_record_input(
        record,
        registry=registry,
        pointer_runtime=dependencies.pointer_runtime,
        state=dependencies.pointer_state,
        keyboard_runtime=dependencies.keyboard_runtime,
        keyboard_ledger=dependencies.keyboard_ledger,
        preserve_focus=preserve_focus,
    )


def _matching_area(
    window: WebHostWindowLifecycleSnapshot,
    lineage: tuple[int, ...],
) -> WebHostAreaLifecycleSnapshot | None:
    identities = frozenset(lineage)
    if not identities:
        return None
    return next((area for area in window.areas if identities.intersection(area.space_pointers)), None)


def _bind_state_to_registry(state: WebHostAreaLifecycleState, registry: WebWindowRegistry) -> None:
    if state.registry is registry:
        return
    state.registry = registry
    state.space_pointers_by_area.clear()
    state.space_pointers_by_record.clear()
    state.record_identity_by_key.clear()
    state.suspended_record_keys.clear()
    state.fullscreen_window_pointers = frozenset()
    state.live_area_keys = frozenset()


def _prune_record_state(state: WebHostAreaLifecycleState, record_keys: set[_RecordKey]) -> None:
    for key in tuple(state.space_pointers_by_record):
        if key not in record_keys:
            state.space_pointers_by_record.pop(key, None)
    for key in tuple(state.record_identity_by_key):
        if key not in record_keys:
            state.record_identity_by_key.pop(key, None)
    state.suspended_record_keys.intersection_update(record_keys)


def _record_key(record: WebWindowRecord) -> _RecordKey:
    return (record.plugin_id, record.window_key)


__all__ = [
    "WebHostAreaLifecycleResult",
    "WebHostAreaLifecycleSnapshot",
    "WebHostAreaLifecycleState",
    "WebHostWindowLifecycleSnapshot",
    "get_web_host_area_lifecycle_state",
    "reconcile_current_web_host_area_layout",
    "reconcile_web_host_area_for_draw",
    "reconcile_web_host_area_layout",
    "visible_web_host_records",
]
