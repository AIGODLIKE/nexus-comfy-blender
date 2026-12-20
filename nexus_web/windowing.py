# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Public independent Web window operations."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Literal, cast

from .area_targets import WebResolvedArea, resolve_area_targets, validate_area_target
from .contracts.errors import WebSessionError, WebSessionErrorCode
from .contracts.provider import WINDOW_FILL_AREA_CAPABILITY, WINDOW_SIDE_PANELS_CAPABILITY
from .contracts.window import WebAreaTarget, WebWindowSpec
from .public import WebAreaSummary, WebWindowInstanceAction

# Backstop when the runtime reports "unbounded" capacity; target opens still
# need a small preflight guard so one call cannot fan out without limit.
_UNBOUNDED_SLOT_PREFLIGHT_LIMIT = 8

if TYPE_CHECKING:
    from .contracts.session import WebSessionInfo
    from .host import WebHostAreaKey, WebHostLifecycleResult, WebHostPlacementRect, WebWindowOpenResult
    from .host.window.session_plan import WebWindowSessionPlan
    from .provider.hooks import WebProviderHook


@dataclass(frozen=True, slots=True)
class WebWindowOpenOptions:
    """Runtime context for opening one independent Web window."""

    plugin_id: str
    client_key: str
    logical_window_key: str | None
    window_key: str
    spec: WebWindowSpec
    default_root: Path | str | None = None
    area_key: WebHostAreaKey | tuple[int, int] | None = None
    container_rect: WebHostPlacementRect | tuple[float, float, float, float] | None = None
    replace_existing: bool = False
    display_scale_multiplier: float = 1.0
    edge_resize: bool = False


@dataclass(frozen=True, slots=True)
class WebPlannedWindowOpen:
    """Preflighted plan for one visible Web window creation."""

    plan: WebWindowSessionPlan
    container_rect: WebHostPlacementRect | None


@dataclass(frozen=True, slots=True)
class WebWindowTargetInstanceResult:
    """Internal per-instance result for a target-aware open call."""

    ok: bool
    logical_window_key: str
    window_key: str
    target_index: int
    target: WebAreaSummary
    action: WebWindowInstanceAction | None
    session: WebSessionInfo | None = None
    error: BaseException | None = None


@dataclass(frozen=True, slots=True)
class WebWindowTargetOpenResult:
    """Internal aggregate result for a target-aware open call."""

    logical_window_key: str
    instances: tuple[WebWindowTargetInstanceResult, ...]


@dataclass(frozen=True, slots=True)
class WebWindowTargetCloseInstanceResult:
    """Internal per-instance result for a logical-window close call."""

    ok: bool
    logical_window_key: str
    window_key: str
    closed: bool
    error: BaseException | None = None


@dataclass(frozen=True, slots=True)
class WebWindowTargetCloseResult:
    """Internal aggregate result for closing one logical window group."""

    logical_window_key: str
    instances: tuple[WebWindowTargetCloseInstanceResult, ...]


def open_window(
    *,
    plugin_id: str,
    client_key: str,
    window_key: str,
    spec: WebWindowSpec,
    default_root: Path | str | None = None,
    area_key: WebHostAreaKey | tuple[int, int] | None = None,
    container_rect: WebHostPlacementRect | tuple[float, float, float, float] | None = None,
    replace_existing: bool = False,
) -> WebWindowOpenResult:
    """Open through the provider selected once for this call."""

    return open_window_with_options(
        WebWindowOpenOptions(
            plugin_id=plugin_id,
            client_key=client_key,
            logical_window_key=None,
            window_key=window_key,
            spec=spec,
            default_root=default_root,
            area_key=area_key,
            container_rect=container_rect,
            replace_existing=replace_existing,
        )
    )


def call_window_provider(
    provider: WebProviderHook,
    operation: Literal["window_open", "window_open_targets"],
    spec: WebWindowSpec,
    **context: object,
) -> object:
    """Send a window declaration using the capabilities of the selected provider."""

    if spec.size.avoid_side_panels is not None and WINDOW_SIDE_PANELS_CAPABILITY not in provider.capability_set:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE, "The active Nexus Web provider does not support avoid_side_panels."
        )
    if spec.size.fill_area is True and WINDOW_FILL_AREA_CAPABILITY not in provider.capability_set:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE, "The active Nexus Web provider does not support window_fill()."
        )
    return provider.call(operation, {**context, "spec": spec, "edge_resize": spec.size.resizable})


def open_window_with_options(options: WebWindowOpenOptions) -> WebWindowOpenResult:
    """Internal opening context shared by the public facade and maintenance clients."""

    from .provider import require_current_provider

    return cast(
        "WebWindowOpenResult",
        call_window_provider(
            require_current_provider(),
            "window_open",
            options.spec,
            plugin_id=options.plugin_id,
            client_key=options.client_key,
            window_key=options.window_key,
            default_root=options.default_root,
            area_key=options.area_key,
            container_rect=options.container_rect,
            replace_existing=options.replace_existing,
            display_scale_multiplier=options.display_scale_multiplier,
        ),
    )


def _open_window_local(options: WebWindowOpenOptions) -> WebWindowOpenResult:
    """Open one independent Nexus Web window through the formal Web host."""

    planned = _plan_window_open(options)
    return _open_planned_window(planned, replace_existing=options.replace_existing)


def open_window_targets(
    *,
    plugin_id: str,
    client_key: str,
    window_key: str,
    spec: WebWindowSpec,
    target: WebAreaTarget,
    default_root: Path | str | None = None,
    replace_existing: bool = False,
    display_scale_multiplier: float = 1.0,
) -> WebWindowTargetOpenResult:
    """Open target instances through the selected provider."""

    from .provider import require_current_provider

    return cast(
        WebWindowTargetOpenResult,
        call_window_provider(
            require_current_provider(),
            "window_open_targets",
            spec,
            plugin_id=plugin_id,
            client_key=client_key,
            window_key=window_key,
            target=target,
            default_root=default_root,
            replace_existing=replace_existing,
            display_scale_multiplier=display_scale_multiplier,
        ),
    )


def _open_window_targets_local(
    options: WebWindowOpenOptions,
    *,
    target: WebAreaTarget,
) -> WebWindowTargetOpenResult:
    """Open one logical Web window into one or more resolved Blender Areas."""

    plugin_id, window_key = options.plugin_id, options.window_key
    replace_existing, display_scale_multiplier = options.replace_existing, options.display_scale_multiplier
    validate_area_target(target)
    if replace_existing:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY,
            "WebWindow target cannot be combined with replace_existing=True.",
        )
    resolved = resolve_area_targets(logical_window_key=window_key, target=target)
    planned, reusable = _preflight_target_open(options=options, target=target, resolved=resolved)
    instances: list[WebWindowTargetInstanceResult] = []
    for item in resolved:
        existing_session = reusable.get(item.window_key)
        if existing_session is not None:
            try:
                _ensure_reused_window_ready(
                    plugin_id=plugin_id, item=item, display_scale_multiplier=display_scale_multiplier
                )
            except RuntimeError as exc:
                instances.append(_target_instance_failed(item, error=exc))
                continue
            instances.append(_target_instance_reused(item, session=existing_session))
            continue
        try:
            opened = _open_planned_window(planned[item.window_key], replace_existing=False)
        except RuntimeError as exc:
            instances.append(_target_instance_failed(item, error=exc))
            continue
        instances.append(_target_instance_opened(item, session=opened.session))
    return WebWindowTargetOpenResult(logical_window_key=window_key, instances=tuple(instances))


def _ensure_reused_window_ready(*, plugin_id: str, item: WebResolvedArea, display_scale_multiplier: float) -> None:
    from .host import ensure_web_window_record_ready, get_web_window_registry

    record = get_web_window_registry().get(plugin_id=plugin_id, window_key=item.window_key)
    if record is None:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_SESSION_MISSING,
            f"WebWindow disappeared before reuse: {item.window_key}.",
        )
    ensure_web_window_record_ready(record)
    if record.auto_display_scale and record.session_id is not None:
        from .host.window.display_scale import set_web_window_scale_multiplier

        set_web_window_scale_multiplier(
            registry=get_web_window_registry(), session_id=record.session_id, multiplier=display_scale_multiplier
        )


def _plan_window_open(options: WebWindowOpenOptions) -> WebPlannedWindowOpen:
    from .host import plan_web_window_session

    resolved_area_key = _resolve_area_key(options.area_key)
    resolved_container = _resolve_container_rect(options.container_rect, area_key=resolved_area_key)
    plan = plan_web_window_session(
        plugin_id=options.plugin_id,
        client_key=options.client_key,
        logical_window_key=options.logical_window_key,
        window_key=options.window_key,
        spec=options.spec,
        default_root=options.default_root,
        area_key=resolved_area_key,
    )
    size = options.spec.size
    if (
        options.edge_resize
        or size.auto_fit
        or size.fill_area is True
        or size.avoid_side_panels is not None
        or size.minimum is not None
        or size.maximum is not None
    ):
        plan = replace(plan, resize_policy=replace(size, resizable=options.edge_resize))
    if options.display_scale_multiplier != 1.0:
        from .host.window.session_plan import with_web_window_scale_multiplier

        plan = with_web_window_scale_multiplier(plan, options.display_scale_multiplier)
    return WebPlannedWindowOpen(plan=plan, container_rect=resolved_container)


def _open_planned_window(
    planned: WebPlannedWindowOpen,
    *,
    replace_existing: bool,
) -> WebWindowOpenResult:
    from .host import open_web_window_session

    return open_web_window_session(
        planned.plan,
        container_rect=planned.container_rect,
        replace_existing=replace_existing,
    )


def close_window(
    *,
    plugin_id: str,
    client_key: str,
    window_key: str,
    reason: str = "window_close",
) -> WebHostLifecycleResult:
    """Close through the provider selected once for this call."""

    from .provider import require_current_provider

    return cast(
        "WebHostLifecycleResult",
        require_current_provider().call(
            "window_close",
            {
                "plugin_id": plugin_id,
                "client_key": client_key,
                "window_key": window_key,
                "reason": reason,
            },
        ),
    )


def _close_window_local(
    *,
    plugin_id: str,
    window_key: str,
    reason: str = "window_close",
) -> WebHostLifecycleResult:
    """Close one independent Nexus Web window through the formal Web host."""

    from .host import close_web_window

    return close_web_window(plugin_id=plugin_id, window_key=window_key, reason=reason)


def close_windows(
    *,
    plugin_id: str,
    client_key: str,
    logical_window_key: str,
    reason: str = "window_close",
) -> WebWindowTargetCloseResult:
    """Close a logical group through the selected provider."""

    from .provider import require_current_provider

    return cast(
        WebWindowTargetCloseResult,
        require_current_provider().call(
            "window_close_group",
            {
                "plugin_id": plugin_id,
                "client_key": client_key,
                "logical_window_key": logical_window_key,
                "reason": reason,
            },
        ),
    )


def _close_windows_local(
    *,
    plugin_id: str,
    client_key: str,
    logical_window_key: str,
    reason: str = "window_close",
) -> WebWindowTargetCloseResult:
    """Close all windows in one plugin client logical-window group."""

    from .host import get_web_window_registry

    records = tuple(
        record
        for record in get_web_window_registry().list_records()
        if (
            record.plugin_id == plugin_id
            and record.client_key == client_key
            and _record_logical_window_key(record) == logical_window_key
        )
    )
    instances: list[WebWindowTargetCloseInstanceResult] = []
    for record in records:
        try:
            result = _close_window_local(plugin_id=plugin_id, window_key=record.window_key, reason=reason)
        except RuntimeError as exc:
            instances.append(_target_close_instance_failed(record, error=exc))
            continue
        instances.append(_target_close_instance_result(record, result=result))
    return WebWindowTargetCloseResult(logical_window_key=logical_window_key, instances=tuple(instances))


def _preflight_target_open(
    *,
    options: WebWindowOpenOptions,
    target: WebAreaTarget,
    resolved: tuple[WebResolvedArea, ...],
) -> tuple[dict[str, WebPlannedWindowOpen], dict[str, WebSessionInfo]]:
    from .host import get_web_window_registry

    plugin_id, client_key = options.plugin_id, options.client_key
    registry = get_web_window_registry()
    planned: dict[str, WebPlannedWindowOpen] = {}
    reusable: dict[str, WebSessionInfo] = {}
    for item in resolved:
        record = registry.get(plugin_id=plugin_id, window_key=item.window_key)
        if record is None:
            planned[item.window_key] = _plan_window_open(
                replace(
                    options,
                    logical_window_key=item.logical_window_key,
                    window_key=item.window_key,
                    area_key=item.area_key,
                    container_rect=item.container_rect,
                    replace_existing=False,
                )
            )
            continue
        _preflight_existing_record(record, client_key=client_key, target=target, resolved=item)
        reusable[item.window_key] = _active_session_for_record(record)
    _preflight_slot_capacity(needed_slots=len(planned))
    return planned, reusable


def _preflight_existing_record(
    record: object,
    *,
    client_key: str,
    target: WebAreaTarget,
    resolved: WebResolvedArea,
) -> None:
    if getattr(record, "client_key", None) != client_key:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_CLIENT_MISMATCH,
            f"WebWindow belongs to another Nexus Web client: {getattr(record, 'window_key', resolved.window_key)}.",
        )
    if _record_logical_window_key(record) != resolved.logical_window_key:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_ALREADY_REGISTERED,
            f"WebWindow key is already registered for a different logical window: {resolved.window_key}.",
        )
    if not _record_matches_resolved_area(record, resolved):
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_ALREADY_REGISTERED,
            f"WebWindow key is already registered for a different Area: {resolved.window_key}.",
        )
    if target.existing == "error":
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_ALREADY_REGISTERED,
            f"WebWindow is already registered: {resolved.window_key}.",
        )


def _record_matches_resolved_area(record: object, resolved: WebResolvedArea) -> bool:
    area_key = getattr(record, "area_key", None)
    return area_key == resolved.area_key


def _active_session_for_record(record: object) -> WebSessionInfo:
    session_id = getattr(record, "session_id", None)
    if not isinstance(session_id, str) or not session_id:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_SESSION_MISSING,
            f"WebWindow session is missing: {getattr(record, 'window_key', '')}.",
        )
    from .runtime.gateway.sessions import get_session

    session = get_session(session_id)
    if session is None:
        raise WebSessionError(
            WebSessionErrorCode.WEB_WINDOW_SESSION_MISSING,
            f"WebWindow session is missing: {getattr(record, 'window_key', '')}.",
        )
    return session


def _preflight_slot_capacity(*, needed_slots: int) -> None:
    if needed_slots <= 0:
        return
    from .runtime.gateway.sessions import get_session_summary

    summary = get_session_summary()
    if summary.max_slots <= 0:
        if needed_slots > _UNBOUNDED_SLOT_PREFLIGHT_LIMIT:
            _raise_slot_limit(needed_slots=needed_slots, available_slots=_UNBOUNDED_SLOT_PREFLIGHT_LIMIT)
        return
    available = max(0, summary.max_slots - summary.occupied_slots)
    if needed_slots > available:
        _raise_slot_limit(needed_slots=needed_slots, available_slots=available)


def _raise_slot_limit(*, needed_slots: int, available_slots: int) -> None:
    msg = f"WebWindow target needs {needed_slots} new slot(s), but only {available_slots} slot(s) are available."
    raise WebSessionError(WebSessionErrorCode.SLOT_LIMIT_REACHED, msg)


def _target_instance_opened(item: WebResolvedArea, *, session: WebSessionInfo) -> WebWindowTargetInstanceResult:
    return WebWindowTargetInstanceResult(
        True, item.logical_window_key, item.window_key, item.target_index, item.target, "opened", session=session
    )


def _target_instance_reused(item: WebResolvedArea, *, session: WebSessionInfo) -> WebWindowTargetInstanceResult:
    return WebWindowTargetInstanceResult(
        True, item.logical_window_key, item.window_key, item.target_index, item.target, "reused", session=session
    )


def _target_instance_failed(item: WebResolvedArea, *, error: BaseException) -> WebWindowTargetInstanceResult:
    return WebWindowTargetInstanceResult(
        False, item.logical_window_key, item.window_key, item.target_index, item.target, None, error=error
    )


def _target_close_instance_result(
    record: object,
    *,
    result: WebHostLifecycleResult,
) -> WebWindowTargetCloseInstanceResult:
    failed = bool(result.failed_session_ids)
    closed = bool(result.closed_records or result.closed_session_ids or result.detached_records)
    return WebWindowTargetCloseInstanceResult(
        ok=not failed,
        logical_window_key=_record_logical_window_key(record),
        window_key=str(getattr(record, "window_key", "")),
        closed=closed,
    )


def _target_close_instance_failed(record: object, *, error: BaseException) -> WebWindowTargetCloseInstanceResult:
    return WebWindowTargetCloseInstanceResult(
        ok=False,
        logical_window_key=_record_logical_window_key(record),
        window_key=str(getattr(record, "window_key", "")),
        closed=False,
        error=error,
    )


def _record_logical_window_key(record: object) -> str:
    window_key = str(getattr(record, "window_key", ""))
    return str(getattr(record, "logical_window_key", window_key))


def _resolve_area_key(value: WebHostAreaKey | tuple[int, int] | None) -> WebHostAreaKey | None:
    from .host import WebHostAreaKey

    if isinstance(value, WebHostAreaKey):
        return value
    if value is not None:
        if len(value) != 2:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY, "WebWindow area_key must be a (window, area) pair."
            )
        window_pointer, area_pointer = (
            _positive_int(value[0], label="window_pointer"),
            _positive_int(value[1], label="area_pointer"),
        )
        return WebHostAreaKey(window_pointer=window_pointer, area_pointer=area_pointer)
    from .backend import current_context_area_key

    snapshot = current_context_area_key()
    if snapshot is None:
        return None
    return WebHostAreaKey(window_pointer=snapshot.window_pointer, area_pointer=snapshot.area_pointer)


def _resolve_container_rect(
    value: WebHostPlacementRect | tuple[float, float, float, float] | None,
    *,
    area_key: WebHostAreaKey | None,
) -> WebHostPlacementRect | None:
    from .host import WebHostPlacementRect

    if isinstance(value, WebHostPlacementRect):
        return value
    if value is not None:
        if len(value) != 4:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_WEB_WINDOW_CONTAINER,
                "WebWindow container_rect must be an (x, y, width, height) tuple.",
            )
        return WebHostPlacementRect(
            x=float(value[0]),
            y=float(value[1]),
            width=float(value[2]),
            height=float(value[3]),
        )
    if area_key is not None:
        from .backend import current_window_region_size_for_area

        size = current_window_region_size_for_area(
            window_pointer=area_key.window_pointer,
            area_pointer=area_key.area_pointer,
        )
        if size is None:
            return None
        width, height = size
        return WebHostPlacementRect(x=0.0, y=0.0, width=float(width), height=float(height))
    from .backend import current_window_region_size

    size = current_window_region_size()
    if size is None:
        return None
    width, height = size
    return WebHostPlacementRect(x=0.0, y=0.0, width=float(width), height=float(height))


def _positive_int(value: object, *, label: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_AREA_KEY, f"WebWindow {label} must be a positive integer."
        )
    return value


__all__ = [
    "WebWindowOpenOptions",
    "WebWindowTargetCloseInstanceResult",
    "WebWindowTargetCloseResult",
    "WebWindowTargetInstanceResult",
    "WebWindowTargetOpenResult",
    "_close_window_local",
    "_close_windows_local",
    "_open_window_local",
    "_open_window_targets_local",
    "close_window",
    "close_windows",
    "open_window",
    "open_window_targets",
]
