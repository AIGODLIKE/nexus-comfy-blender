"""Web-owned registry for independent Web window records."""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import cast

from ...contracts.errors import WebSessionError, WebSessionErrorCode
from ...contracts.interaction import WebHitTestMode
from ...contracts.session import WebSessionInfo, WebSessionStatus
from ...contracts.source import WebSourceInfo, WebWindowSourcePlan
from ...contracts.thread_affinity import assert_main_thread
from ...contracts.window import (
    WebBackingPixelSize,
    WebBrowserStateSpec,
    WebExternalFilesSpec,
    WebResourceIOSpec,
    WebViewportSize,
    WebWindowPlacement,
    WebWindowRect,
    WebWindowSize,
)
from ...identity.resolution import shared_namespace
from ...runtime.gateway.source import clear_window_source
from ...runtime.geometry import expected_web_window_pixel_size
from ...sharing import get_or_create_owned_state

_HOST_NAMESPACE = shared_namespace("host")
_WINDOW_REGISTRY_NAME = "window_registry"
_UNSET_MANUAL_POSITION = object()


@dataclass(frozen=True, slots=True)
class WebHostAreaKey:
    """Stable Blender window/area identity without importing bpy."""

    window_pointer: int
    area_pointer: int


@dataclass(frozen=True, slots=True)
class WebWindowRecord:
    """One host-owned independent Web window record."""

    plugin_id: str
    client_key: str
    logical_window_key: str
    window_key: str
    window_id: str
    source_plan: WebWindowSourcePlan
    source: WebSourceInfo
    rect: WebWindowRect
    viewport: WebViewportSize
    pixel_size: WebBackingPixelSize
    scale_factor: float
    area_key: WebHostAreaKey | None = None
    placement: WebWindowPlacement | None = None
    manual_position: tuple[float, float] | None = None
    browser_state: WebBrowserStateSpec | None = None
    browser_state_key: str | None = None
    session_id: str | None = None
    surface_id: str | None = None
    focused: bool = False
    z_index: int = 0
    title: str | None = None
    debug_name: str | None = None
    external_files: WebExternalFilesSpec | None = None
    resource_io: WebResourceIOSpec | None = None
    auto_reload: bool = False
    local_entry: Path | None = None
    html_transparent_controls_surface: bool = False
    html_transparent_at_open: bool | None = None
    # True when the window was planned without an explicit display scale: the
    # host then owns keeping scale_factor in sync with the window's display.
    # Explicit fixed-scale windows stay outside automatic display following.
    auto_display_scale: bool = False
    display_refresh_hz: float | None = None
    cef_target_fps: int = 120
    hidden: bool = False


def _new_window_records() -> dict[tuple[str, str], WebWindowRecord]:
    return {}


@dataclass(slots=True)
class _WindowResizePolicy:
    session_id: str
    size: WebWindowSize
    preferred: WebViewportSize
    layout_pending: bool = False


@dataclass(slots=True)
class WebWindowRegistry:
    """Process-shared host registry for Web window records."""

    records: dict[tuple[str, str], WebWindowRecord] = field(default_factory=_new_window_records)
    resize_policies: dict[tuple[str, str], _WindowResizePolicy] = field(
        default_factory=dict[tuple[str, str], _WindowResizePolicy]
    )
    z_counter: int = 0

    def register(self, record: WebWindowRecord, *, replace_existing: bool = False) -> WebWindowRecord:
        assert_main_thread("WebWindowRegistry", "register")
        normalized = _validate_record(record)
        key = _record_key(plugin_id=normalized.plugin_id, window_key=normalized.window_key)
        if not replace_existing and key in self.records:
            raise WebSessionError(
                WebSessionErrorCode.WEB_WINDOW_ALREADY_REGISTERED,
                f"WebWindow is already registered: {normalized.plugin_id}/{normalized.window_key}.",
            )
        if normalized.z_index <= 0:
            normalized = replace(normalized, z_index=self._next_z_index())
        else:
            self.z_counter = max(self.z_counter, normalized.z_index)
        self.records[key] = normalized
        return normalized

    def get(self, *, plugin_id: str, window_key: str) -> WebWindowRecord | None:
        return self.records.get(_record_key(plugin_id=plugin_id, window_key=window_key))

    def close(self, *, plugin_id: str, window_key: str) -> WebWindowRecord | None:
        assert_main_thread("WebWindowRegistry", "close")
        key = _record_key(plugin_id=plugin_id, window_key=window_key)
        self.resize_policies.pop(key, None)
        return self.records.pop(key, None)

    def resize_policy(self, record: WebWindowRecord) -> WebWindowSize | None:
        policy = self.resize_policies.get((record.plugin_id, record.window_key))
        if policy is None or policy.session_id != record.session_id:
            return None
        return policy.size

    def set_resize_policy(self, record: WebWindowRecord, policy: WebWindowSize | None) -> None:
        assert_main_thread("WebWindowRegistry", "set_resize_policy")
        key = (record.plugin_id, record.window_key)
        if policy is None or record.session_id is None:
            self.resize_policies.pop(key, None)
        else:
            self.resize_policies[key] = _WindowResizePolicy(record.session_id, policy, WebViewportSize(*policy.initial))

    def preferred_viewport(self, record: WebWindowRecord) -> WebViewportSize:
        policy = self.resize_policies.get((record.plugin_id, record.window_key))
        return record.viewport if policy is None or policy.session_id != record.session_id else policy.preferred

    def set_preferred_viewport(self, record: WebWindowRecord, viewport: WebViewportSize) -> None:
        assert_main_thread("WebWindowRegistry", "set_preferred_viewport")
        policy = self.resize_policies.get((record.plugin_id, record.window_key))
        if policy is not None and policy.session_id == record.session_id:
            policy.preferred = viewport

    def accept_manual_size(self, record: WebWindowRecord, session: WebSessionInfo, direction: tuple[int, int]) -> None:
        policy = self.resize_policies.get((record.plugin_id, record.window_key))
        if policy is None or policy.session_id != session.session_id or not policy.size.auto_fit:
            return
        current = session.css_viewport_size
        policy.preferred = WebViewportSize(
            current.width if direction[0] and current.width != record.viewport.width else policy.preferred.width,
            current.height if direction[1] and current.height != record.viewport.height else policy.preferred.height,
        )

    def begin_resize_layout(self, record: WebWindowRecord, session: WebSessionInfo, *, force: bool = False) -> None:
        policy = self.resize_policies.get((record.plugin_id, record.window_key))
        if policy is not None and policy.session_id == session.session_id:
            policy.layout_pending |= force or session.hit_snapshot is not None or session.drag_snapshot is not None

    def resize_blocks_page_press(self, record: WebWindowRecord, session: WebSessionInfo) -> bool:
        policy = self.resize_policies.get((record.plugin_id, record.window_key))
        if policy is None or policy.session_id != session.session_id:
            return False
        if session.status == WebSessionStatus.WAITING_FIRST_FRAME:
            return True
        if not policy.layout_pending or session.interaction.hit_test == WebHitTestMode.RECTANGLE:
            return False
        hit, drag = session.hit_snapshot, session.drag_snapshot
        if hit is not None and drag is not None:
            policy.layout_pending = False
        return policy.layout_pending

    def list_records(self) -> tuple[WebWindowRecord, ...]:
        return tuple(sorted(self.records.values(), key=lambda record: record.z_index))

    def set_hidden(self, record: WebWindowRecord, hidden: bool) -> WebWindowRecord:
        current = self._require(plugin_id=record.plugin_id, window_key=record.window_key)
        updated = replace(current, hidden=hidden, focused=False)
        self.records[(record.plugin_id, record.window_key)] = updated
        return updated

    def clear(self) -> None:
        assert_main_thread("WebWindowRegistry", "clear")
        self.records.clear()
        self.resize_policies.clear()
        self.z_counter = 0

    def bind_session(
        self,
        *,
        plugin_id: str,
        window_key: str,
        session_id: str,
        surface_id: str | None,
    ) -> WebWindowRecord:
        assert_main_thread("WebWindowRegistry", "bind_session")
        record = self._require(plugin_id=plugin_id, window_key=window_key)
        updated = replace(
            record,
            session_id=_normalize_required_text(session_id, label="session_id", allow_nul=False),
            surface_id=None
            if surface_id is None
            else _normalize_required_text(surface_id, label="surface_id", allow_nul=False),
        )
        self.records[_record_key(plugin_id=plugin_id, window_key=window_key)] = updated
        return updated

    def focus(self, *, plugin_id: str, window_key: str) -> WebWindowRecord:
        assert_main_thread("WebWindowRegistry", "focus")
        target = self._require(plugin_id=plugin_id, window_key=window_key)
        target_key = _record_key(plugin_id=plugin_id, window_key=window_key)
        next_z = self._next_z_index()
        for key, record in tuple(self.records.items()):
            self.records[key] = replace(record, focused=False)
        focused = replace(target, focused=True, z_index=next_z)
        self.records[target_key] = focused
        return focused

    def blur_all(self) -> tuple[WebWindowRecord, ...]:
        assert_main_thread("WebWindowRegistry", "blur_all")
        blurred: list[WebWindowRecord] = []
        for key, record in tuple(self.records.items()):
            if not record.focused:
                continue
            updated = replace(record, focused=False)
            self.records[key] = updated
            blurred.append(updated)
        return tuple(blurred)

    def update_area_key(
        self,
        *,
        plugin_id: str,
        window_key: str,
        area_key: WebHostAreaKey,
    ) -> WebWindowRecord:
        """Move one live record to the Area currently owning its editor content."""

        assert_main_thread("WebWindowRegistry", "update_area_key")
        record = self._require(plugin_id=plugin_id, window_key=window_key)
        updated = replace(record, area_key=_validate_area_key(area_key))
        self.records[_record_key(plugin_id=plugin_id, window_key=window_key)] = updated
        return updated

    def update_rect(
        self,
        *,
        plugin_id: str,
        window_key: str,
        rect: WebWindowRect,
        manual_position: tuple[float, float] | None = None,
    ) -> WebWindowRecord:
        assert_main_thread("WebWindowRegistry", "update_rect")
        record = self._require(plugin_id=plugin_id, window_key=window_key)
        _validate_rect(rect)
        if rect.width != record.pixel_size.width or rect.height != record.pixel_size.height:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD,
                "WebWindow record rect size must equal pixel size; use update_geometry for resizing.",
            )
        updated = replace(record, rect=rect, manual_position=_normalize_manual_position(manual_position))
        self.records[_record_key(plugin_id=plugin_id, window_key=window_key)] = updated
        return updated

    def update_placement(
        self,
        *,
        plugin_id: str,
        window_key: str,
        placement: WebWindowPlacement | None,
        manual_position: tuple[float, float] | None | object = _UNSET_MANUAL_POSITION,
    ) -> WebWindowRecord:
        """Update stored placement policy and optional manual position."""

        assert_main_thread("WebWindowRegistry", "update_placement")
        record = self._require(plugin_id=plugin_id, window_key=window_key)
        resolved_manual = (
            record.manual_position
            if manual_position is _UNSET_MANUAL_POSITION
            else _normalize_manual_position(cast("tuple[float, float] | None", manual_position))
        )
        updated = replace(record, placement=placement, manual_position=resolved_manual)
        self.records[_record_key(plugin_id=plugin_id, window_key=window_key)] = updated
        return updated

    def update_geometry(
        self,
        *,
        plugin_id: str,
        window_key: str,
        rect: WebWindowRect,
        viewport: WebViewportSize,
        pixel_size: WebBackingPixelSize,
        scale_factor: float,
        manual_position: tuple[float, float] | None = None,
        auto_display_scale: bool | None = None,
    ) -> WebWindowRecord:
        """Record a complete runtime geometry tuple after a session update."""

        assert_main_thread("WebWindowRegistry", "update_geometry")
        record = self._require(plugin_id=plugin_id, window_key=window_key)
        _validate_geometry(rect=rect, viewport=viewport, pixel_size=pixel_size, scale_factor=scale_factor)
        updated = replace(
            record,
            rect=rect,
            viewport=viewport,
            pixel_size=pixel_size,
            scale_factor=scale_factor,
            auto_display_scale=record.auto_display_scale if auto_display_scale is None else auto_display_scale,
            manual_position=record.manual_position
            if manual_position is None
            else _normalize_manual_position(manual_position),
        )
        self.records[_record_key(plugin_id=plugin_id, window_key=window_key)] = updated
        return updated

    def update_frame_rate(
        self,
        *,
        plugin_id: str,
        window_key: str,
        display_refresh_hz: float | None,
        cef_target_fps: int,
    ) -> WebWindowRecord:
        """Record the display refresh truth accepted by the helper surface."""

        assert_main_thread("WebWindowRegistry", "update_frame_rate")
        record = self._require(plugin_id=plugin_id, window_key=window_key)
        updated = replace(
            record,
            display_refresh_hz=display_refresh_hz,
            cef_target_fps=cef_target_fps,
        )
        normalized = _validate_record(updated)
        self.records[_record_key(plugin_id=plugin_id, window_key=window_key)] = normalized
        return normalized

    def _require(self, *, plugin_id: str, window_key: str) -> WebWindowRecord:
        record = self.get(plugin_id=plugin_id, window_key=window_key)
        if record is None:
            raise WebSessionError(
                WebSessionErrorCode.WEB_WINDOW_NOT_REGISTERED,
                f"WebWindow is not registered: {plugin_id}/{window_key}.",
            )
        return record

    def _next_z_index(self) -> int:
        assert_main_thread("WebWindowRegistry", "next_z_index")
        self.z_counter += 1
        return self.z_counter


def get_web_window_registry() -> WebWindowRegistry:
    """Return the process-shared Web window registry."""

    raw = cast(
        object,
        get_or_create_owned_state(
            namespace=_HOST_NAMESPACE,
            name=_WINDOW_REGISTRY_NAME,
            state_kind="host.window_registry",
            state_abi=1,
            factory=WebWindowRegistry,
        ),
    )
    if isinstance(raw, WebWindowRegistry):
        return raw
    raise RuntimeError("Nexus Web host window registry slot is invalid.")


def clear_web_window_records() -> None:
    """Clear all host window records."""

    get_web_window_registry().clear()


def registered_session_ids(registry: WebWindowRegistry) -> tuple[str, ...]:
    """Return the session ids of every record that has one bound."""

    return tuple(record.session_id for record in registry.list_records() if record.session_id is not None)


def _validate_record(record: WebWindowRecord) -> WebWindowRecord:
    plugin_id = _normalize_required_text(record.plugin_id, label="plugin_id", allow_nul=False)
    client_key = _normalize_required_text(record.client_key, label="client_key", allow_nul=False)
    logical_window_key = _normalize_required_text(
        getattr(record, "logical_window_key", record.window_key),
        label="logical_window_key",
        allow_nul=False,
    )
    window_key = _normalize_required_text(record.window_key, label="window_key", allow_nul=False)
    window_id = _normalize_required_text(record.window_id, label="window_id", allow_nul=False)
    _validate_rect(record.rect)
    if record.viewport.width <= 0 or record.viewport.height <= 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, "WebWindow record viewport must be positive."
        )
    if record.pixel_size.width <= 0 or record.pixel_size.height <= 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, "WebWindow record pixel size must be positive."
        )
    if not math.isfinite(record.scale_factor) or record.scale_factor <= 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, "WebWindow record scale_factor must be positive."
        )
    _validate_frame_rate(record)
    auto_reload = cast(object, record.auto_reload)
    if not isinstance(auto_reload, bool):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, "WebWindow record auto_reload must be a boolean."
        )
    local_entry = record.local_entry
    local_root = record.source_plan.local_root
    if record.auto_reload and (local_entry is None or local_root is None):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD,
            "WebWindow auto_reload requires a local resource root and entry file.",
        )
    if local_entry is not None and local_root is not None:
        try:
            local_entry.resolve(strict=False).relative_to(local_root.expanduser().resolve(strict=False))
        except (OSError, ValueError) as exc:
            raise WebSessionError(
                WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD,
                "WebWindow local entry must stay inside its local resource root.",
            ) from exc
    return replace(
        record,
        plugin_id=plugin_id,
        client_key=client_key,
        logical_window_key=logical_window_key,
        window_key=window_key,
        window_id=window_id,
        area_key=_validate_area_key(record.area_key),
        manual_position=_normalize_manual_position(record.manual_position),
    )


def _validate_frame_rate(record: WebWindowRecord) -> None:
    display_refresh_hz = cast(object, record.display_refresh_hz)
    if display_refresh_hz is not None and (
        isinstance(display_refresh_hz, bool)
        or not isinstance(display_refresh_hz, (int, float))
        or not math.isfinite(display_refresh_hz)
        or display_refresh_hz <= 1.0
        or display_refresh_hz > 1000.0
    ):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD,
            "WebWindow record display_refresh_hz must be a valid refresh rate.",
        )
    cef_target_fps = cast(object, record.cef_target_fps)
    if isinstance(cef_target_fps, bool) or not isinstance(cef_target_fps, int) or not 30 <= cef_target_fps <= 144:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD,
            "WebWindow record cef_target_fps must be an integer between 30 and 144.",
        )


def _validate_rect(rect: WebWindowRect) -> None:
    if rect.width <= 0 or rect.height <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, "WebWindow record rect must be positive.")


def _validate_geometry(
    *,
    rect: WebWindowRect,
    viewport: WebViewportSize,
    pixel_size: WebBackingPixelSize,
    scale_factor: float,
) -> None:
    _validate_rect(rect)
    if viewport.width <= 0 or viewport.height <= 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, "WebWindow record viewport must be positive."
        )
    if pixel_size.width <= 0 or pixel_size.height <= 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, "WebWindow record pixel size must be positive."
        )
    if not math.isfinite(scale_factor) or scale_factor <= 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, "WebWindow record scale_factor must be positive."
        )
    expected_size = expected_web_window_pixel_size(viewport, scale_factor)
    if pixel_size.width != expected_size.width or pixel_size.height != expected_size.height:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD,
            "WebWindow record pixel size must match viewport and scale_factor.",
        )
    if rect.width != pixel_size.width or rect.height != pixel_size.height:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD,
            "WebWindow record rect size must equal pixel size.",
        )


def _validate_area_key(area_key: WebHostAreaKey | None) -> WebHostAreaKey | None:
    if area_key is None:
        return None
    if (
        isinstance(area_key.window_pointer, bool)
        or isinstance(area_key.area_pointer, bool)
        or area_key.window_pointer <= 0
        or area_key.area_pointer <= 0
    ):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, "WebWindow area key pointers must be positive."
        )
    return area_key


def _normalize_manual_position(value: object | None) -> tuple[float, float] | None:
    if value is None:
        return None
    if not isinstance(value, tuple):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, "WebWindow manual_position must be an (x, y) pair."
        )
    values = cast(tuple[object, ...], value)
    if len(values) != 2:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, "WebWindow manual_position must be an (x, y) pair."
        )
    return (_manual_position_axis(values[0]), _manual_position_axis(values[1]))


def _manual_position_axis(value: object) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, "WebWindow manual_position must be finite."
        )
    number = float(value)
    if not math.isfinite(number):
        raise WebSessionError(
            WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, "WebWindow manual_position must be finite."
        )
    return number


def _record_key(*, plugin_id: str, window_key: str) -> tuple[str, str]:
    return (
        _normalize_required_text(plugin_id, label="plugin_id", allow_nul=False),
        _normalize_required_text(window_key, label="window_key", allow_nul=False),
    )


def _normalize_required_text(value: str, *, label: str, allow_nul: bool) -> str:
    normalized = str(value).strip()
    if not normalized:
        raise WebSessionError(WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, f"WebWindow {label} must be non-empty.")
    if not allow_nul and "\0" in normalized:
        raise WebSessionError(WebSessionErrorCode.INVALID_WEB_WINDOW_RECORD, f"WebWindow {label} must not contain NUL.")
    return normalized


def clear_record_source(record: WebWindowRecord) -> None:
    """Release the window record's registered local resource root, if any."""

    root_id = record.source.resource_root_id
    if root_id is None:
        return
    clear_window_source(plugin_id=record.plugin_id, client_key=record.client_key, root_id=root_id)


__all__ = [
    "WebHostAreaKey",
    "WebWindowRecord",
    "WebWindowRegistry",
    "clear_record_source",
    "clear_web_window_records",
    "get_web_window_registry",
    "registered_session_ids",
]
