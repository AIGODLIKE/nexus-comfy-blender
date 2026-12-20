"""Build formal Web window session requests from WebWindow declarations."""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast
from urllib.parse import quote

from ...backend.viewport.display import web_frame_rate_for_refresh_hz
from ...contracts.errors import WebSessionError, WebSessionErrorCode
from ...contracts.interaction import WebDragRegionMode, WebHitTestMode
from ...contracts.session import WebSessionRequest
from ...contracts.source import WebLocalApp, WebWindowSourcePlan
from ...contracts.window import (
    WebBackingPixelSize,
    WebBrowserStateSpec,
    WebExternalFilesSpec,
    WebInteractionPolicy,
    WebResourceIOSpec,
    WebViewportSize,
    WebWindowRect,
    WebWindowSize,
    WebWindowSpec,
)
from ...runtime.gateway.source import (
    create_window_source_plan,
    validate_window_size,
)
from ...runtime.geometry import expected_web_window_pixel_size, validate_web_window_geometry
from ...runtime.source.page_validation import validate_auto_fit_placement, validate_window_placement
from ...runtime.source.value_validation import validate_bool
from .placement import WebHostPlacementRect, fit_window_geometry
from .registry import WebHostAreaKey, WebWindowRecord
from .titlebar_recovery import resize_container_for_area


@dataclass(frozen=True, slots=True)
class WebWindowSessionPlan:
    """Host plan for registering and opening one independent Web window."""

    record: WebWindowRecord
    session_request: WebSessionRequest
    display_scale_multiplier: float = 1.0
    resize_policy: WebWindowSize | None = None


def plan_web_window_session(
    *,
    plugin_id: str,
    client_key: str,
    window_key: str,
    spec: WebWindowSpec,
    default_root: Path | str | None = None,
    root_id: str | None = None,
    logical_window_key: str | None = None,
    area_key: WebHostAreaKey | None = None,
    position: tuple[int, int] = (0, 0),
    display_scale: float | None = None,
) -> WebWindowSessionPlan:
    """Return a host record and session request for a WebWindow declaration."""

    plugin_id = _required_text(plugin_id, label="plugin_id", allow_nul=False)
    client_key = _required_text(client_key, label="client_key", allow_nul=False)
    window_key = _required_text(window_key, label="window_key", allow_nul=False)
    viewport = _required_viewport(spec)
    if spec.placement is not None:
        validate_window_placement(spec.placement)
    validate_auto_fit_placement(spec.size, spec.placement)
    if spec.transparent is not None:
        validate_bool(
            cast(object, spec.transparent),
            label="transparent",
            owner="web.window()",
            error_code=WebSessionErrorCode.INVALID_SESSION_REQUEST,
        )
    effective_logical_window_key = _logical_window_key(logical_window_key, fallback=window_key)
    effective_root_id = root_id if root_id is not None else _default_root_id(plugin_id=plugin_id, window_key=window_key)
    source_plan = create_window_source_plan(
        client_key=client_key,
        plugin_id=plugin_id,
        app=spec.app,
        default_root=default_root,
        root_id=effective_root_id,
    )
    session_rect, pixel_size, scale_factor = _planned_geometry(
        viewport, position=position, display_scale=display_scale, area_key=area_key
    )
    validate_web_window_geometry(
        rect=session_rect,
        css_viewport_size=viewport,
        pixel_size=pixel_size,
        scale_factor=scale_factor,
    )
    browser_state = _normalized_browser_state_spec(spec.browser_state)
    browser_state_key = _browser_state_key(
        browser_state,
        plugin_id=plugin_id,
        client_key=client_key,
        window_key=window_key,
    )
    interaction = _interaction_policy(
        spec, transparent_hint=source_plan.html_hints.transparent if source_plan.html_hints else None
    )
    display_refresh_hz = _resolve_display_refresh_hz(area_key)
    cef_target_fps = web_frame_rate_for_refresh_hz(display_refresh_hz)
    session_request = WebSessionRequest(
        plugin_id=plugin_id,
        client_key=client_key,
        source=source_plan.source,
        browser_state_key=browser_state_key,
        window_key=window_key,
        rect=session_rect,
        css_viewport_size=viewport,
        pixel_size=pixel_size,
        scale_factor=scale_factor,
        interaction=interaction,
        debug_name=spec.debug_label,
        display_refresh_hz=display_refresh_hz,
        cef_target_fps=cef_target_fps,
    )
    record = _window_record(
        logical_window_key=effective_logical_window_key,
        window_key=window_key,
        spec=spec,
        source_plan=source_plan,
        session_request=session_request,
        area_key=area_key,
        browser_state=browser_state,
        browser_state_key=browser_state_key,
        auto_display_scale=display_scale is None,
    )
    return WebWindowSessionPlan(record=record, session_request=session_request)


def with_web_window_scale_multiplier(plan: WebWindowSessionPlan, multiplier: float) -> WebWindowSessionPlan:
    """Compose extra scale before creating a surface, retaining automatic following."""

    from .display_scale import multiplied_display_scale

    record = plan.record
    if not record.auto_display_scale:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_PLAN, "A fixed-scale plan cannot follow a display."
        )
    base_scale = record.scale_factor / plan.display_scale_multiplier
    scale = multiplied_display_scale(base_scale, multiplier)
    pixel_size = expected_web_window_pixel_size(record.viewport, scale)
    rect = replace(record.rect, width=pixel_size.width, height=pixel_size.height)
    return WebWindowSessionPlan(
        record=replace(record, rect=rect, pixel_size=pixel_size, scale_factor=scale),
        session_request=replace(plan.session_request, rect=rect, pixel_size=pixel_size, scale_factor=scale),
        display_scale_multiplier=multiplier,
        resize_policy=plan.resize_policy,
    )


def _logical_window_key(value: str | None, *, fallback: str) -> str:
    if value is None:
        return fallback
    return _required_text(value, label="logical_window_key", allow_nul=False)


def _window_record(
    *,
    logical_window_key: str,
    window_key: str,
    spec: WebWindowSpec,
    source_plan: WebWindowSourcePlan,
    session_request: WebSessionRequest,
    area_key: WebHostAreaKey | None,
    browser_state: WebBrowserStateSpec,
    browser_state_key: str,
    auto_display_scale: bool,
) -> WebWindowRecord:
    return WebWindowRecord(
        plugin_id=session_request.plugin_id,
        client_key=session_request.client_key,
        logical_window_key=logical_window_key,
        window_key=window_key,
        window_id=_window_id(plugin_id=session_request.plugin_id, window_key=window_key),
        source_plan=source_plan,
        source=source_plan.source,
        rect=session_request.rect,
        viewport=session_request.css_viewport_size,
        pixel_size=session_request.pixel_size,
        scale_factor=session_request.scale_factor,
        area_key=area_key,
        placement=spec.placement,
        manual_position=_manual_position(spec),
        browser_state=browser_state,
        browser_state_key=browser_state_key,
        title=spec.title,
        debug_name=spec.debug_label,
        external_files=_normalized_external_files_spec(spec),
        resource_io=_normalized_resource_io_spec(spec),
        auto_reload=source_plan.auto_reload,
        local_entry=source_plan.local_entry,
        html_transparent_controls_surface=spec.transparent is None,
        html_transparent_at_open=False if source_plan.html_hints is None else bool(source_plan.html_hints.transparent),
        auto_display_scale=auto_display_scale,
        display_refresh_hz=session_request.display_refresh_hz,
        cef_target_fps=session_request.cef_target_fps,
    )


def _resolve_display_refresh_hz(area_key: WebHostAreaKey | None) -> float | None:
    from ...backend import current_display_refresh_hz

    return current_display_refresh_hz(window_pointer=None if area_key is None else area_key.window_pointer)


def _required_viewport(spec: WebWindowSpec) -> WebViewportSize:
    viewport = _viewport_for_spec(spec)
    if viewport is None:
        # Fail loud instead of silently opening an unusable 16x16 window:
        # every openable window must declare its host-owned size.
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SIZE,
            "Web window size is undeclared: set WebWindowSpec.size with web.window_size((width, height)).",
        )
    return viewport


def _planned_geometry(
    viewport: WebViewportSize,
    *,
    position: tuple[int, int],
    display_scale: float | None,
    area_key: WebHostAreaKey | None,
) -> tuple[WebWindowRect, WebBackingPixelSize, float]:
    """Derive draw rect, backing pixel size, and device scale from one scale.

    Both sizes come from the same rounding helper so the backing texture is
    exactly 1:1 with the framebuffer pixels the window occupies. Deriving them
    here (instead of accepting them from callers) is what makes oversampled or
    blurry window geometry unrepresentable at the planning layer.
    """

    scale_factor = _resolve_display_scale(display_scale, area_key=area_key)
    pixel_size = expected_web_window_pixel_size(viewport, scale_factor)
    rect = WebWindowRect(x=position[0], y=position[1], width=pixel_size.width, height=pixel_size.height)
    return rect, pixel_size, scale_factor


def _resolve_display_scale(display_scale: float | None, *, area_key: WebHostAreaKey | None) -> float:
    if display_scale is None:
        # The Blender backend owns this truth. Resolving with the target
        # window pointer keeps the first frame correct on mixed-DPI setups
        # (the display-scale watcher would otherwise fix it one beat later).
        # Resolve lazily so host planning stays importable and testable
        # without a Blender runtime, where the backend falls back to 1.0.
        from ...backend import current_web_window_display_scale

        return current_web_window_display_scale(window_pointer=None if area_key is None else area_key.window_pointer)
    if not math.isfinite(display_scale) or display_scale <= 0.0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_PLAN,
            "WebWindow display_scale must be a positive finite number.",
        )
    return float(display_scale)


def _viewport_for_spec(spec: WebWindowSpec) -> WebViewportSize | None:
    size = cast(WebWindowSize | None, spec.size)
    if size is None:
        return None
    size = validate_window_size(size)
    return WebViewportSize(width=size.initial[0], height=size.initial[1])


def _normalized_external_files_spec(spec: WebWindowSpec) -> WebExternalFilesSpec | None:
    external_files = spec.external_files
    if external_files is not None and not isinstance(spec.app, WebLocalApp):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_PERMISSION,
            "web.external_files() is only available for web.local_app() windows.",
        )
    if external_files is None:
        return None
    from ...api import external_files as normalize_external_files

    return normalize_external_files(
        accept=external_files.accept,
        gestures=external_files.gestures,
        max_files=external_files.max_files,
        max_file_bytes=external_files.max_file_bytes,
        max_batch_bytes=external_files.max_batch_bytes,
    )


def _normalized_browser_state_spec(browser_state: WebBrowserStateSpec | None) -> WebBrowserStateSpec:
    if browser_state is None:
        return WebBrowserStateSpec(kind="plugin")
    from ...api import _normalize_browser_state_spec

    return _normalize_browser_state_spec(browser_state)


def _normalized_resource_io_spec(spec: WebWindowSpec) -> WebResourceIOSpec | None:
    """Re-validate a declared Resource IO policy and gate it to local_app windows.

    Same reasoning as ``_normalized_external_files_spec``: WebResourceIOSpec and
    its nested specs are public, directly constructible dataclasses, so a
    plugin author can hand one to ``web.window()`` without ever going through
    ``api_resource_io.py``'s validation. Re-running that validation here is
    what makes the window record's resource_io field a trustworthy source for
    wire-time source/policy checks. Native file dialogs and real filesystem
    access are local_app-only, mirroring external_files.
    """

    resource_io = spec.resource_io
    if resource_io is None:
        return None
    if not isinstance(spec.app, WebLocalApp):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_PERMISSION,
            "web.resource_io() is only available for web.local_app() windows.",
        )
    from ...api_resource_io import resource_exports, resource_imports
    from ...api_resource_io import resource_io as build_resource_io

    normalized_imports = (
        None
        if resource_io.imports is None
        else resource_imports(
            accept=resource_io.imports.accept,
            sources=resource_io.imports.sources,
            max_files=resource_io.imports.max_files,
            max_file_bytes=resource_io.imports.max_file_bytes,
            max_batch_bytes=resource_io.imports.max_batch_bytes,
            directory_recursive=resource_io.imports.directory_recursive,
            max_directory_files=resource_io.imports.max_directory_files,
        )
    )
    normalized_exports = (
        None
        if resource_io.exports is None
        else resource_exports(
            accept=resource_io.exports.accept,
            max_file_bytes=resource_io.exports.max_file_bytes,
            max_batch_bytes=resource_io.exports.max_batch_bytes,
            overwrite=resource_io.exports.overwrite,
        )
    )
    return build_resource_io(imports=normalized_imports, exports=normalized_exports)


def _interaction_policy(spec: WebWindowSpec, *, transparent_hint: bool | None) -> WebInteractionPolicy:
    transparent = bool(transparent_hint) if spec.transparent is None else spec.transparent
    if not transparent:
        return WebInteractionPolicy()
    return WebInteractionPolicy(
        transparent=True,
        hit_test=WebHitTestMode.VISIBLE,
        drag_region=WebDragRegionMode.CSS,
    )


def _manual_position(spec: WebWindowSpec) -> tuple[float, float] | None:
    placement = spec.placement
    if placement is None or placement.mode != "position":
        return None
    return placement.position


def _browser_state_key(
    browser_state: WebBrowserStateSpec,
    *,
    plugin_id: str,
    client_key: str,
    window_key: str,
) -> str:
    kind = browser_state.kind
    if kind == "plugin":
        return f"plugin/{_key_fragment(plugin_id)}"
    if kind == "client":
        return f"client/{_key_fragment(plugin_id)}/{_key_fragment(client_key)}"
    if kind == "window":
        return f"window/{_key_fragment(plugin_id)}/{_key_fragment(window_key)}"
    if kind == "ephemeral":
        return f"ephemeral/{_key_fragment(plugin_id)}/{_key_fragment(window_key)}/{uuid.uuid4().hex}"
    if kind == "named":
        return f"named/{_key_fragment(plugin_id)}/{_key_fragment(cast(str, browser_state.name))}"
    raise WebSessionError(WebSessionErrorCode.INVALID_BROWSER_STATE, f"Unsupported browser_state kind: {kind}.")


def _window_id(*, plugin_id: str, window_key: str) -> str:
    return f"{_key_fragment(plugin_id)}:{_key_fragment(window_key)}"


def _default_root_id(*, plugin_id: str, window_key: str) -> str:
    return f"web-window-{_key_fragment(plugin_id)}-{_key_fragment(window_key)}"


def _key_fragment(value: str) -> str:
    normalized = _required_text(value, label="key", allow_nul=True)
    # Escape delimiters and the escape marker itself so an encoded name cannot
    # alias a literal name. Keep existing plain-name browser-state identities.
    fragment = "".join(char if char.isalnum() or char in "-_." else quote(char, safe="") for char in normalized)
    # Native validation strips dots, underscores and non-ASCII characters.
    # Escape one character only when the part would otherwise become empty.
    if not any(char.isascii() and (char.isalnum() or char == "-") for char in fragment):
        prefix = "".join(f"%{byte:02X}" for byte in fragment[0].encode("utf-8"))
        fragment = f"{prefix}{fragment[1:]}"
    return fragment


def _required_text(value: str, *, label: str, allow_nul: bool) -> str:
    normalized = str(value).strip()
    if not normalized:
        raise WebSessionError(WebSessionErrorCode.INVALID_WEB_WINDOW_PLAN, f"WebWindow {label} must be non-empty.")
    if not allow_nul and "\0" in normalized:
        raise WebSessionError(WebSessionErrorCode.INVALID_WEB_WINDOW_PLAN, f"WebWindow {label} must not contain NUL.")
    return normalized


__all__ = ["WebWindowSessionPlan", "plan_web_window_session"]


def fit_web_window_plan(plan: WebWindowSessionPlan, container: WebHostPlacementRect | None) -> WebWindowSessionPlan:
    policy = plan.resize_policy
    if policy is None or (not policy.auto_fit and policy.fill_area is not True):
        return plan
    record = plan.record
    if policy.fill_area is True:
        from .fill_layout import fill_window_geometry

        geometry = fill_window_geometry(
            policy,
            scale_factor=record.scale_factor,
            container=container,
            area_key=record.area_key,
        )
        if geometry is None:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_WEB_WINDOW_PLAN,
                "A window_fill() window requires an available target editor region.",
            )
    else:
        geometry = fit_window_geometry(
            record,
            policy,
            WebViewportSize(*policy.initial),
            scale_factor=record.scale_factor,
            container=None if container is None else resize_container_for_area(record.area_key, container, policy),
        )
        if geometry is None:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_WEB_WINDOW_PLAN,
                "An auto-fit window requires an available target editor region.",
            )
    rect, viewport = geometry
    pixels = expected_web_window_pixel_size(viewport, record.scale_factor)
    return replace(
        plan,
        record=replace(record, rect=rect, viewport=viewport, pixel_size=pixels),
        session_request=replace(plan.session_request, rect=rect, css_viewport_size=viewport, pixel_size=pixels),
    )
