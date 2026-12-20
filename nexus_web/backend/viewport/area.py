"""Blender backend area helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from ...contracts.errors import ignore_exception
from .. import environment

_BINDABLE_AREA_SPACE_CLASS_NAMES: tuple[tuple[str, str], ...] = (
    ("VIEW_3D", "SpaceView3D"),
    ("NODE_EDITOR", "SpaceNodeEditor"),
    ("IMAGE_EDITOR", "SpaceImageEditor"),
    ("SEQUENCE_EDITOR", "SpaceSequenceEditor"),
    ("CLIP_EDITOR", "SpaceClipEditor"),
    ("DOPESHEET_EDITOR", "SpaceDopeSheetEditor"),
    ("GRAPH_EDITOR", "SpaceGraphEditor"),
    ("NLA_EDITOR", "SpaceNLA"),
    ("TEXT_EDITOR", "SpaceTextEditor"),
    ("SPREADSHEET", "SpaceSpreadsheet"),
)
_BINDABLE_AREA_TYPES: frozenset[str] = frozenset(area_type for area_type, _ in _BINDABLE_AREA_SPACE_CLASS_NAMES)


@dataclass(frozen=True, slots=True)
class AreaRegionSnapshot:
    """Stable facts copied from one Blender region."""

    region_type: str
    x: int
    y: int
    width: int
    height: int
    region_pointer: int | None = None


@dataclass(frozen=True, slots=True)
class BlenderAreaKeySnapshot:
    """Stable Blender window/area identity copied behind the backend boundary."""

    window_pointer: int
    area_pointer: int


@dataclass(frozen=True, slots=True)
class BlenderAreaLifecycleSnapshot:
    """Area identity plus the editor-content identities currently attached to it."""

    area_pointer: int
    space_pointers: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class BlenderWindowLifecycleSnapshot:
    """Current layout facts for one Blender window."""

    window_pointer: int
    fullscreen: bool
    areas: tuple[BlenderAreaLifecycleSnapshot, ...]


@dataclass(frozen=True, slots=True)
class BlenderAreaPointSnapshot:
    """Stable bindable-editor area hit copied behind the backend boundary."""

    window_pointer: int
    area_pointer: int
    region_x: float
    region_y: float
    # True when the window-space point also falls inside a non-WINDOW region
    # (N-panel/UI, TOOLS, HEADER...) overlapping the WINDOW region. Host input
    # must pass such points through so Blender UI keeps priority.
    over_blocking_panel: bool = False
    region_pointer: int | None = None


@dataclass(frozen=True, slots=True)
class BlenderAreaCandidateSnapshot:
    """Backend-only target facts copied from one bindable Blender Area."""

    window_pointer: int
    area_pointer: int
    area_type: str
    space_type: str | None
    tree_type: str | None
    window_region: AreaRegionSnapshot
    is_current: bool
    window_index: int
    area_index: int


def snapshot_area_regions(area: object) -> tuple[AreaRegionSnapshot, ...]:
    """Copy region geometry from one Blender Area-like object."""

    return tuple(
        AreaRegionSnapshot(
            region_type=str(getattr(region, "type", "")),
            x=int(getattr(region, "x", 0)),
            y=int(getattr(region, "y", 0)),
            width=int(getattr(region, "width", 0)),
            height=int(getattr(region, "height", 0)),
            region_pointer=_object_pointer(region),
        )
        for region in getattr(area, "regions", ())
    )


def current_context_area_key(context: object | None = None) -> BlenderAreaKeySnapshot | None:
    """Return the current Blender window/area key without exposing ``bpy``."""

    if context is None:
        module = environment.load_bpy_module()
        if module is None:
            return None
        active_context = getattr(module, "context", None)
    else:
        active_context = context
    window_pointer = _object_pointer(getattr(active_context, "window", None))
    area = getattr(active_context, "area", None)
    if getattr(area, "type", None) not in _BINDABLE_AREA_TYPES:
        return None
    area_pointer = _object_pointer(area)
    if window_pointer is None or area_pointer is None:
        return None
    return BlenderAreaKeySnapshot(window_pointer=window_pointer, area_pointer=area_pointer)


def current_context_area_space_pointers(context: object | None = None) -> tuple[int, ...]:
    """Return editor-content identities for the current bindable Area."""

    active_context = _active_context(context)
    area = getattr(active_context, "area", None)
    if getattr(area, "type", None) not in _BINDABLE_AREA_TYPES:
        return ()
    return _area_space_pointers(area)


def current_window_region_size(context: object | None = None) -> tuple[int, int] | None:
    """Return the current bindable-editor WINDOW region size without exposing ``bpy``."""

    if context is None:
        module = environment.load_bpy_module()
        if module is None:
            return None
        active_context = getattr(module, "context", None)
    else:
        active_context = context
    area = getattr(active_context, "area", None)
    if getattr(area, "type", None) not in _BINDABLE_AREA_TYPES:
        return None
    for region in snapshot_area_regions(area):
        if region.region_type == "WINDOW":
            return (max(1, region.width), max(1, region.height))
    return None


def current_window_region_size_for_area(
    *,
    window_pointer: int,
    area_pointer: int,
    context: object | None = None,
) -> tuple[int, int] | None:
    """Return one bindable-editor WINDOW region size by stable Blender area key."""

    area = find_bindable_area_by_key(context, window_pointer=window_pointer, area_pointer=area_pointer)
    if area is None:
        return None
    for region in snapshot_area_regions(area):
        if region.region_type == "WINDOW":
            return (max(1, region.width), max(1, region.height))
    return None


def current_window_region_rect_for_area(
    *,
    window_pointer: int,
    area_pointer: int,
    context: object | None = None,
) -> AreaRegionSnapshot | None:
    """Return one bindable-editor WINDOW region rect by stable Blender area key."""

    area = find_bindable_area_by_key(context, window_pointer=window_pointer, area_pointer=area_pointer)
    if area is None:
        return None
    for region in snapshot_area_regions(area):
        if region.region_type == "WINDOW":
            return AreaRegionSnapshot(
                region_type=region.region_type,
                x=region.x,
                y=region.y,
                width=max(1, region.width),
                height=max(1, region.height),
            )
    return None


def window_side_panel_bounds_for_area(*, window_pointer: int, area_pointer: int) -> tuple[int, int] | None:
    """Return the horizontal input interval in WINDOW-local pixels."""
    area = find_bindable_area_by_key(None, window_pointer=window_pointer, area_pointer=area_pointer)
    regions = snapshot_area_regions(area)
    window = next((region for region in regions if region.region_type == "WINDOW"), None)
    if window is None:
        return None
    start, end = window.x, window.x + window.width
    left, right = start, end
    for region in regions:
        if not _overlapping_side_panel(region, window):
            continue
        if region.x <= start + 1 < region.x + region.width:
            left = max(left, region.x + region.width)
        if region.x < end - 1 <= region.x + region.width:
            right = min(right, region.x)
    return (left - start, right - start) if left < right and (left, right) != (start, end) else None


def _overlapping_side_panel(region: AreaRegionSnapshot, window: AreaRegionSnapshot) -> bool:
    return (
        region.region_type in {"TOOLS", "UI"}
        and min(region.width, region.height) > 1
        and region.y < window.y + window.height
        and region.y + region.height > window.y
    )


def area_at_window_point(
    context: object | None = None,
    *,
    window_x: float,
    window_y: float,
) -> BlenderAreaPointSnapshot | None:
    """Resolve a Blender window-space point to a bindable-editor Area-local point."""

    active_context = _active_context(context)
    active_window = getattr(active_context, "window", None)
    for area in _iter_window_bindable_areas(active_context, active_window):
        target = _area_point_for_window_area(
            active_window,
            area,
            window_x=float(window_x),
            window_y=float(window_y),
        )
        if target is not None:
            return target
    return None


def _area_key_for_window_area(window: object | None, area: object | None) -> BlenderAreaKeySnapshot | None:
    if getattr(area, "type", None) not in _BINDABLE_AREA_TYPES:
        return None
    window_pointer = _object_pointer(window)
    area_pointer = _object_pointer(area)
    if window_pointer is None or area_pointer is None:
        return None
    return BlenderAreaKeySnapshot(window_pointer=window_pointer, area_pointer=area_pointer)


def _area_point_for_window_area(
    window: object | None,
    area: object | None,
    *,
    window_x: float,
    window_y: float,
) -> BlenderAreaPointSnapshot | None:
    key = _area_key_for_window_area(window, area)
    if key is None:
        return None
    window_region: AreaRegionSnapshot | None = None
    over_blocking_panel = False
    for region in snapshot_area_regions(area):
        if not _region_contains_window_point(region, window_x=window_x, window_y=window_y):
            continue
        if region.region_type == "WINDOW":
            if window_region is None:
                window_region = region
        else:
            # Cursor also lies on a non-WINDOW region; see
            # BlenderAreaPointSnapshot.over_blocking_panel for the rationale.
            over_blocking_panel = True
    if window_region is None:
        return None
    return BlenderAreaPointSnapshot(
        window_pointer=key.window_pointer,
        area_pointer=key.area_pointer,
        region_x=window_x - float(window_region.x),
        region_y=window_y - float(window_region.y),
        over_blocking_panel=over_blocking_panel,
        region_pointer=window_region.region_pointer,
    )


def _region_contains_window_point(region: AreaRegionSnapshot, *, window_x: float, window_y: float) -> bool:
    return float(region.x) <= window_x < float(region.x + region.width) and float(region.y) <= window_y < float(
        region.y + region.height
    )


def _append_unique_area_key(
    keys: list[BlenderAreaKeySnapshot],
    seen: set[tuple[int, int]],
    key: BlenderAreaKeySnapshot | None,
) -> None:
    if key is None:
        return
    identity = (key.window_pointer, key.area_pointer)
    if identity in seen:
        return
    seen.add(identity)
    keys.append(key)


def list_bindable_area_keys(context: object | None = None) -> tuple[BlenderAreaKeySnapshot, ...]:
    """Return stable keys for currently alive bindable-editor areas."""

    module = environment.load_bpy_module()
    if module is None:
        return ()
    active_context = getattr(module, "context", None) if context is None else context
    keys: list[BlenderAreaKeySnapshot] = []
    seen: set[tuple[int, int]] = set()
    active_window = getattr(active_context, "window", None)
    for area in _context_bindable_areas(active_context):
        _append_unique_area_key(keys, seen, _area_key_for_window_area(active_window, area))
    window_manager = getattr(active_context, "window_manager", None)
    for window in getattr(window_manager, "windows", ()):
        for area in _context_bindable_areas(window):
            _append_unique_area_key(keys, seen, _area_key_for_window_area(window, area))
    return tuple(keys)


def list_window_area_lifecycle_snapshots(
    context: object | None = None,
) -> tuple[BlenderWindowLifecycleSnapshot, ...]:
    """Return window layouts with stable editor-content identities."""

    module = environment.load_bpy_module()
    if module is None:
        return ()
    active_context = getattr(module, "context", None) if context is None else context
    active_window = getattr(active_context, "window", None)
    window_manager = getattr(active_context, "window_manager", None)
    windows: list[tuple[int, object]] = []
    seen_windows: set[int] = set()
    for window in (active_window, *getattr(window_manager, "windows", ())):
        window_pointer = _object_pointer(window)
        if window_pointer is None or window_pointer in seen_windows:
            continue
        seen_windows.add(window_pointer)
        windows.append((window_pointer, window))
    snapshots: list[BlenderWindowLifecycleSnapshot] = []
    for window_pointer, window in windows:
        areas = tuple(
            BlenderAreaLifecycleSnapshot(
                area_pointer=area_pointer,
                space_pointers=_area_space_pointers(area),
            )
            for area in _context_bindable_areas(window)
            if (area_pointer := _object_pointer(area)) is not None
        )
        screen = getattr(window, "screen", None)
        snapshots.append(
            BlenderWindowLifecycleSnapshot(
                window_pointer=window_pointer,
                fullscreen=bool(getattr(screen, "show_fullscreen", False)),
                areas=areas,
            )
        )
    return tuple(snapshots)


def list_area_candidates(context: object | None = None) -> tuple[BlenderAreaCandidateSnapshot, ...]:
    """Return rich target candidates for currently alive bindable-editor areas."""

    module = environment.load_bpy_module()
    if module is None:
        return ()
    active_context = getattr(module, "context", None) if context is None else context
    active_window = getattr(active_context, "window", None)
    active_area = getattr(active_context, "area", None)
    current_identity = (_object_pointer(active_window), _object_pointer(active_area))
    candidates: list[BlenderAreaCandidateSnapshot] = []
    seen: set[tuple[int, int]] = set()

    for area_index, area in enumerate(_context_bindable_areas(active_context)):
        _append_area_candidate(
            candidates,
            seen,
            window=active_window,
            area=area,
            current_identity=current_identity,
            window_index=-1,
            area_index=area_index,
        )

    window_manager = getattr(active_context, "window_manager", None)
    for window_index, window in enumerate(getattr(window_manager, "windows", ())):
        for area_index, area in enumerate(_context_bindable_areas(window)):
            _append_area_candidate(
                candidates,
                seen,
                window=window,
                area=area,
                current_identity=current_identity,
                window_index=window_index,
                area_index=area_index,
            )
    return tuple(sorted(candidates, key=_area_candidate_sort_key))


def _append_area_candidate(
    candidates: list[BlenderAreaCandidateSnapshot],
    seen: set[tuple[int, int]],
    *,
    window: object | None,
    area: object | None,
    current_identity: tuple[int | None, int | None],
    window_index: int,
    area_index: int,
) -> None:
    key = _area_key_for_window_area(window, area)
    if key is None:
        return
    identity = (key.window_pointer, key.area_pointer)
    if identity in seen:
        return
    region = _window_region_snapshot(area)
    if region is None:
        return
    seen.add(identity)
    active_space = _active_space(area)
    candidates.append(
        BlenderAreaCandidateSnapshot(
            window_pointer=key.window_pointer,
            area_pointer=key.area_pointer,
            area_type=str(getattr(area, "type", "")),
            space_type=_optional_text(getattr(active_space, "type", None)),
            tree_type=_optional_text(getattr(active_space, "tree_type", None)),
            window_region=region,
            is_current=identity == current_identity,
            window_index=window_index,
            area_index=area_index,
        )
    )


def _area_candidate_sort_key(candidate: BlenderAreaCandidateSnapshot) -> tuple[int, int, int]:
    return (0 if candidate.is_current else 1, candidate.window_index, candidate.area_index)


def _window_region_snapshot(area: object | None) -> AreaRegionSnapshot | None:
    for region in snapshot_area_regions(area):
        if region.region_type == "WINDOW" and region.width > 0 and region.height > 0:
            return AreaRegionSnapshot(
                region_type=region.region_type,
                x=region.x,
                y=region.y,
                width=region.width,
                height=region.height,
            )
    return None


def _active_space(area: object | None) -> object | None:
    spaces = getattr(area, "spaces", None)
    return getattr(spaces, "active", None)


def _area_space_pointers(area: object | None) -> tuple[int, ...]:
    pointers: list[int] = []
    for space in getattr(area, "spaces", ()):
        pointer = _object_pointer(space)
        if pointer is not None:
            pointers.append(pointer)
    return tuple(pointers)


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _object_pointer(value: object | None) -> int | None:
    if value is None:
        return None
    as_pointer = getattr(value, "as_pointer", None)
    if not callable(as_pointer):
        return None
    try:
        pointer = as_pointer()
    except RuntimeError as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to read Blender object pointer",
            throttle_key="NexusWebBackend:object_pointer",
        )
        return None
    if not isinstance(pointer, int) or isinstance(pointer, bool) or pointer <= 0:
        return None
    return pointer


def _context_bindable_areas(context: object | None) -> tuple[object, ...]:
    screen = getattr(context, "screen", None)
    areas = getattr(screen, "areas", ())
    return tuple(area for area in areas if getattr(area, "type", None) in _BINDABLE_AREA_TYPES)


def _active_context(context: object | None) -> object | None:
    if context is not None:
        return context
    module = environment.load_bpy_module()
    if module is None:
        return None
    return getattr(module, "context", None)


def _iter_window_bindable_areas(context: object | None, window: object | None) -> tuple[object, ...]:
    seen: set[int] = set()
    areas: list[object] = []
    for area in (*_context_bindable_areas(context), *_context_bindable_areas(window)):
        area_pointer = _object_pointer(area)
        if area_pointer is None or area_pointer in seen:
            continue
        seen.add(area_pointer)
        areas.append(area)
    return tuple(areas)


def find_bindable_area_by_key(
    context: object | None,
    *,
    window_pointer: int,
    area_pointer: int,
) -> object | None:
    active_context = _active_context(context)
    active_window = getattr(active_context, "window", None)
    if _object_pointer(active_window) == window_pointer:
        area = _find_area_by_pointer(
            _iter_window_bindable_areas(active_context, active_window), area_pointer=area_pointer
        )
        if area is not None:
            return area
    window_manager = getattr(active_context, "window_manager", None)
    for window in getattr(window_manager, "windows", ()):
        if _object_pointer(window) != window_pointer:
            continue
        return _find_area_by_pointer(_iter_window_bindable_areas(window, window), area_pointer=area_pointer)
    return None


def find_window_by_pointer(window_pointer: int) -> object | None:
    module = environment.load_bpy_module()
    if module is None:
        return None
    context = getattr(module, "context", None)
    window_manager = getattr(context, "window_manager", None)
    try:
        for window in getattr(window_manager, "windows", ()):
            if _object_pointer(window) == window_pointer:
                return cast(object, window)
    except (RuntimeError, TypeError) as exc:
        # bpy_struct raises RuntimeError when the underlying C pointer is freed
        # mid-iteration (e.g. window closed during addon reload).
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to resolve Blender window pointer",
            throttle_key="NexusWebBackend:find_window_by_pointer",
        )
    except ReferenceError as exc:
        # Python-side weak reference to the window_manager expired; treat as gone.
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to resolve Blender window pointer",
            throttle_key="NexusWebBackend:find_window_by_pointer",
        )
    return None


def _find_area_by_pointer(areas: tuple[object, ...], *, area_pointer: int) -> object | None:
    for area in areas:
        if _object_pointer(area) == area_pointer:
            return area
    return None
