"""Temporary page visibility without destroying the browser session."""

from __future__ import annotations

import math

from ...contracts.thread_affinity import assert_main_thread
from ...contracts.window import WebViewportSize, WebWindowRect
from .registry import WebHostAreaKey, WebWindowRecord, get_web_window_registry


def owned_window(plugin_id: str, client_key: str, window_key: str) -> WebWindowRecord | None:
    assert_main_thread("WebWindow", "visibility")
    record = get_web_window_registry().get(plugin_id=plugin_id, window_key=window_key)
    if record is not None and record.client_key != client_key:
        raise ValueError("Web window belongs to another client.")
    return record


def restore_window(record: WebWindowRecord) -> bool:
    from ...backend.viewport.area import current_context_area_key, find_bindable_area_by_key
    from ...backend.viewport.draw import tag_bindable_redraw
    from ..drag.session import drag_store, finish_drag
    from ..input.pointer.runtime import GatewayWebHostPointerPort
    from .area_lifecycle import get_web_host_area_lifecycle_state
    from .surface_geometry import sync_helper_surface_geometry

    registry = get_web_window_registry()
    current = registry.get(plugin_id=record.plugin_id, window_key=record.window_key)
    if current is None or current.session_id != record.session_id or current.area_key is None:
        return False
    drag = drag_store().active
    if drag is not None and drag.record.session_id == current.session_id:
        finish_drag("cancelled", "cancelled_by_plugin")
        current = registry.get(plugin_id=record.plugin_id, window_key=record.window_key)
        return current is not None and not current.hidden
    if not current.hidden:
        return True
    key = current.area_key
    assert key is not None
    area = find_bindable_area_by_key(None, window_pointer=key.window_pointer, area_pointer=key.area_pointer)
    if area is None:
        target = current_context_area_key()
        if target is None or target.window_pointer != key.window_pointer:
            return False
        current = registry.update_area_key(
            plugin_id=current.plugin_id,
            window_key=current.window_key,
            area_key=WebHostAreaKey(target.window_pointer, target.area_pointer),
        )
        lifecycle = get_web_host_area_lifecycle_state()
        identity = (current.plugin_id, current.window_key)
        lifecycle.suspended_record_keys.discard(identity)
        lifecycle.space_pointers_by_record.pop(identity, None)
        sync_helper_surface_geometry(GatewayWebHostPointerPort(), current, owner_label="WebWindowVisibility")
    current = _fit_restore(current)
    registry.set_hidden(current, False)
    tag_bindable_redraw(area_keys=None, force=True)
    return True


def _fit_restore(record: WebWindowRecord) -> WebWindowRecord:
    from ...backend.viewport.area import current_window_region_size_for_area
    from ...runtime.geometry import expected_web_window_pixel_size
    from .surface_geometry import sync_helper_surface_geometry
    from .titlebar_recovery import GatewayWebHostTitlebarRecoveryPort, recover_record_titlebar_in_current_area

    policy = get_web_window_registry().resize_policy(record)
    if policy is not None and (policy.auto_fit or policy.fill_area is True) and record.auto_display_scale:
        from .display_scale import restore_auto_fit_window

        return restore_auto_fit_window(record)
    key = record.area_key
    if key is None or record.session_id is None:
        return record
    size = current_window_region_size_for_area(window_pointer=key.window_pointer, area_pointer=key.area_pointer)
    if size is None:
        return record
    if policy is not None and policy.fill_area is True:
        from .fill_layout import fill_window_geometry
        from .titlebar_recovery import WebTitlebarContainerRect

        geometry = fill_window_geometry(
            policy,
            scale_factor=record.scale_factor,
            container=WebTitlebarContainerRect(0.0, 0.0, float(size[0]), float(size[1])),
            area_key=key,
        )
        if geometry is None:
            return record
        rect, viewport = geometry
        pixels = expected_web_window_pixel_size(viewport, record.scale_factor)
    else:
        viewport = WebViewportSize(
            max(1, min(record.viewport.width, math.floor((size[0] - 16) / record.scale_factor))),
            max(1, min(record.viewport.height, math.floor((size[1] - 16) / record.scale_factor))),
        )
        pixels = expected_web_window_pixel_size(viewport, record.scale_factor)
        rect = WebWindowRect(
            max(0, min(record.rect.x, size[0] - pixels.width)),
            max(0, min(record.rect.y, size[1] - pixels.height)),
            pixels.width,
            pixels.height,
        )
        if policy is not None and policy.avoid_side_panels is True:
            rect = recover_record_titlebar_in_current_area(record, rect=rect, resize_policy=policy)
    if record.rect == rect and record.viewport == viewport:
        return record
    port = GatewayWebHostTitlebarRecoveryPort()
    session = port.update_visible_session_geometry(
        record.session_id,
        rect=rect,
        css_viewport_size=viewport,
        pixel_size=pixels,
        scale_factor=record.scale_factor,
    )
    updated = get_web_window_registry().update_geometry(
        plugin_id=record.plugin_id,
        window_key=record.window_key,
        rect=session.rect,
        viewport=session.css_viewport_size,
        pixel_size=session.pixel_size,
        scale_factor=session.scale_factor,
        manual_position=(float(session.rect.x), float(session.rect.y)),
    )
    sync_helper_surface_geometry(port, updated, owner_label="WebWindowVisibility")
    return updated
