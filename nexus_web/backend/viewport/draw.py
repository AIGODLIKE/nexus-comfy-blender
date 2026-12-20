"""Blender backend draw helpers."""

from __future__ import annotations

import time as _time
from collections.abc import Callable, MutableMapping, Sequence
from types import ModuleType
from typing import TypeVar

from ...contracts.errors import ignore_exception
from .. import environment
from ..driver_state import driver_namespace, update_driver_namespace
from . import area as area_backend
from .display import metrics as display

_T = TypeVar("_T")

# Hard cap on tag_redraw rate to prevent runaway redraws when the display
# refresh rate query fails or returns an unusually high value.
_REDRAW_FPS_CAP = 144.0
_MAX_REDRAW_GATE_EARLY_TOLERANCE_SECONDS = 0.001
_next_redraw_perf_by_area: dict[tuple[int, int], tuple[float, float]] = {}


def run_with_alpha_blend(callback: Callable[[], _T]) -> _T:
    """Run a draw callback with Blender alpha blending enabled."""

    module = environment.load_gpu_module()
    if module is None:
        return callback()
    state = getattr(module, "state", None)
    blend_get = getattr(state, "blend_get", None)
    blend_set = getattr(state, "blend_set", None)
    if not callable(blend_get) or not callable(blend_set):
        return callback()
    try:
        previous_blend = blend_get()
        blend_set("ALPHA")
    except (RuntimeError, TypeError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to enter alpha blend scope",
            throttle_key="NexusWebBackend:alpha_blend_enter",
        )
        return callback()
    try:
        return callback()
    finally:
        try:
            blend_set(previous_blend)
        except (RuntimeError, TypeError) as exc:
            ignore_exception(
                "NexusWebBackend",
                exc,
                "failed to restore alpha blend scope",
                throttle_key="NexusWebBackend:alpha_blend_restore",
            )


def tag_bindable_redraw(
    context: object | None = None,
    *,
    area_keys: Sequence[tuple[int, int]] | None = None,
    force: bool = False,
) -> bool:
    """Tag bindable editor areas for redraw through the Web backend boundary.

    When ``area_keys`` is given, only those (window_pointer, area_pointer) areas
    are tagged, so editors without a Web window are not forced to redraw. When it
    is None, every bindable area is tagged. ``force`` bypasses the redraw rate
    gate for one-shot correctness events such as window teardown.
    """

    module = environment.load_bpy_module()
    if module is None:
        return False
    active_context = getattr(module, "context", None) if context is None else context
    if area_keys is not None:
        return _tag_keyed_areas_redraw(active_context, area_keys, force=force)
    tagged = False
    for area in area_backend._context_bindable_areas(active_context):
        if _tag_area_redraw(area):
            tagged = True
    window_manager = getattr(active_context, "window_manager", None)
    for window in getattr(window_manager, "windows", ()):
        for area in area_backend._context_bindable_areas(window):
            if _tag_area_redraw(area):
                tagged = True
    return tagged


def _tag_keyed_areas_redraw(
    active_context: object,
    area_keys: Sequence[tuple[int, int]],
    *,
    force: bool,
) -> bool:
    tagged = False
    for window_pointer, area_pointer in tuple(area_keys):
        if not force and not _redraw_fps_gate_open(window_pointer, area_pointer):
            continue
        area = area_backend.find_bindable_area_by_key(
            active_context, window_pointer=window_pointer, area_pointer=area_pointer
        )
        if _tag_area_redraw(area):
            tagged = True
    return tagged


def _tag_area_redraw(area: object | None) -> bool:
    tag_redraw = getattr(area, "tag_redraw", None)
    if not callable(tag_redraw):
        return False
    tag_redraw()
    return True


def _redraw_fps_gate_open(window_pointer: int, area_pointer: int) -> bool:
    now = _time.perf_counter()
    area_key = (window_pointer, area_pointer)
    interval = _min_redraw_interval(window_pointer)
    previous = _next_redraw_perf_by_area.get(area_key)
    if previous is None or interval <= 0.0 or previous[1] != interval:
        _next_redraw_perf_by_area[area_key] = (now + interval, interval)
        return True
    next_redraw, _previous_interval = previous
    tolerance = min(_MAX_REDRAW_GATE_EARLY_TOLERANCE_SECONDS, interval * 0.1)
    if now + tolerance < next_redraw:
        return False
    if now >= next_redraw:
        elapsed_intervals = int((now - next_redraw) // interval) + 1
        next_due = next_redraw + elapsed_intervals * interval
    else:
        next_due = next_redraw + interval
    _next_redraw_perf_by_area[area_key] = (next_due, interval)
    return True


def _min_redraw_interval(window_pointer: int | None) -> float:
    refresh = display.current_display_refresh_hz(window_pointer=window_pointer)
    target = _REDRAW_FPS_CAP if refresh is None else min(refresh, _REDRAW_FPS_CAP)
    return 0.0 if target <= 0.0 else 1.0 / target


_DRAW_HANDLER_GENERATION_KEY = "nexus_web.backend.draw_handler_generation"


def _draw_handler_generation(namespace: MutableMapping[str, object]) -> int:
    current = namespace.get(_DRAW_HANDLER_GENERATION_KEY)
    if isinstance(current, int) and not isinstance(current, bool):
        return current
    return 0


def _bump_draw_handler_generation() -> int:
    def bump(namespace: MutableMapping[str, object]) -> int:
        next_generation = _draw_handler_generation(namespace) + 1
        namespace[_DRAW_HANDLER_GENERATION_KEY] = next_generation
        return next_generation

    return update_driver_namespace(bump)


def _current_draw_handler_generation() -> int:
    return _draw_handler_generation(driver_namespace())


def _guard_draw_callback(callback: Callable[..., object], *, generation: int) -> Callable[..., None]:
    # Reload or Core/Web coexistence can leave stale draw handlers attached. Each
    # register/unregister bumps the generation, so earlier callbacks return early
    # instead of touching torn-down state.
    def _guarded(*args: object) -> None:
        try:
            if _current_draw_handler_generation() != generation:
                return
        except RuntimeError:
            return
        callback(*args)

    return _guarded


def _space_type(module: ModuleType, class_name: str) -> object | None:
    types = getattr(module, "types", None)
    space_cls: object | None = getattr(types, class_name, None)
    if space_cls is None:
        return None
    if not callable(getattr(space_cls, "draw_handler_add", None)):
        return None
    if not callable(getattr(space_cls, "draw_handler_remove", None)):
        return None
    return space_cls


def _add_bindable_handlers(
    module: ModuleType,
    guarded: Callable[..., None],
    args: Sequence[object],
    *,
    region_type: str,
    draw_type: str,
) -> dict[str, object]:
    """Register one ``guarded`` draw handler per bindable editor space.

    Registration is atomic: if any space fails mid-way, already-registered
    handlers are removed before the error propagates, so callers always see a
    complete mapping or no side effects.
    """

    handlers: dict[str, object] = {}
    try:
        for area_type, class_name in area_backend._BINDABLE_AREA_SPACE_CLASS_NAMES:
            space_cls = _space_type(module, class_name)
            if space_cls is None:
                continue
            add_handler = getattr(space_cls, "draw_handler_add", None)
            if not callable(add_handler):
                continue
            handlers[area_type] = add_handler(guarded, tuple(args), region_type, draw_type)
    except (RuntimeError, TypeError):
        _remove_bindable_handlers(module, handlers, region_type=region_type)
        raise
    return handlers


def request_cleanup_draw(callback: Callable[[], None]) -> Callable[[], None]:
    """Keep a teardown-only hook alive until the native reaper consumes its result."""
    module = environment.require_bpy_module()
    handles = _add_bindable_handlers(module, callback, (), region_type="WINDOW", draw_type="POST_PIXEL")

    def remove() -> None:
        _remove_bindable_handlers(module, handles, region_type="WINDOW")

    try:
        tag_bindable_redraw(force=True)
    except (ReferenceError, RuntimeError, TypeError):
        remove()
        raise
    return remove


def add_bindable_draw_handlers(
    callback: Callable[..., object],
    args: Sequence[object] = (),
    *,
    region_type: str = "WINDOW",
    draw_type: str = "POST_PIXEL",
) -> dict[str, object]:
    """Register one draw handler per bindable editor space behind the boundary.

    Bumps the draw-handler generation so any stale handler left over from a
    reload or Core/Web coexistence is neutralised, then registers fresh handlers
    carrying the new generation. Returns a mapping of area type to its opaque
    handler.
    """

    module = environment.require_bpy_module()
    guarded = _guard_draw_callback(callback, generation=_bump_draw_handler_generation())
    return _add_bindable_handlers(module, guarded, args, region_type=region_type, draw_type=draw_type)


def raise_bindable_draw_handlers(
    callback: Callable[..., object],
    previous_handles: dict[str, object],
    args: Sequence[object] = (),
    *,
    region_type: str = "WINDOW",
    draw_type: str = "POST_PIXEL",
) -> dict[str, object]:
    """Re-register draw handlers on top without advancing the generation.

    A freshly added draw handler paints last within a space type, so re-adding
    the Web handlers lifts the whole Web layer above a coexisting Core
    extension's handlers. The generation is read but deliberately NOT bumped: the
    new callbacks capture the current generation so they survive the
    stale-callback guard, and the previous handlers are removed without a bump so
    the just-added handlers are never neutralised. The new handlers are added
    before the previous ones are removed, so a failed re-add leaves the existing
    handlers intact. Returns the new area-type-to-handler mapping.
    """

    module = environment.require_bpy_module()
    guarded = _guard_draw_callback(callback, generation=_current_draw_handler_generation())
    handlers = _add_bindable_handlers(module, guarded, args, region_type=region_type, draw_type=draw_type)
    _remove_bindable_handlers(module, previous_handles, region_type=region_type)
    return handlers


def remove_bindable_draw_handlers(handles: dict[str, object], *, region_type: str = "WINDOW") -> None:
    """Remove draw handlers from bindable editor spaces behind the boundary."""

    # Bump first so any in-flight callback that fires before the remove
    # completes will see a mismatched generation and bail out early.
    try:
        _bump_draw_handler_generation()
        _remove_bindable_handlers(environment.require_bpy_module(), handles, region_type=region_type)
    finally:
        _next_redraw_perf_by_area.clear()


def _remove_bindable_handlers(
    module: ModuleType,
    handles: dict[str, object],
    *,
    region_type: str,
) -> None:
    types = getattr(module, "types", None)
    for area_type, class_name in area_backend._BINDABLE_AREA_SPACE_CLASS_NAMES:
        handle = handles.get(area_type)
        if handle is None:
            continue
        space_cls = getattr(types, class_name, None)
        remove_handler = getattr(space_cls, "draw_handler_remove", None)
        if not callable(remove_handler):
            continue
        try:
            remove_handler(handle, region_type)
        except (RuntimeError, TypeError) as exc:
            ignore_exception(
                "NexusWebBackend",
                exc,
                "failed to remove bindable draw handler",
                throttle_key=f"NexusWebBackend:remove_draw_handler:{area_type}",
            )
