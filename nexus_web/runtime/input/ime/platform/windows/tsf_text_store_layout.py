"""Layout and text extent helpers for the Windows TSF TextStore."""

from __future__ import annotations

from collections.abc import Callable
from ctypes import byref, c_void_p, wintypes
from dataclasses import dataclass
from typing import cast

from ...text_ranges import python_range_from_utf16, range_targets_anchor, utf16_offset
from . import tsf_geometry as _tsf_geometry
from .platform_api import POINT, RECT, get_user32
from .tsf_com import (
    read_point as _read_point,
)
from .tsf_com import (
    write_bool as _write_bool,
)
from .tsf_com import (
    write_hwnd as _write_hwnd,
)
from .tsf_com import (
    write_long as _write_long,
)
from .tsf_com import (
    write_rect as _write_rect,
)
from .tsf_text_store_state import _normalize_text_range, _TextStoreStateBase
from .tsf_types import (
    E_INVALIDARG as _E_INVALIDARG,
)
from .tsf_types import (
    GXFPF_NEAREST as _GXFPF_NEAREST,
)
from .tsf_types import (
    GXFPF_ROUND_NEAREST as _GXFPF_ROUND_NEAREST,
)
from .tsf_types import (
    S_OK as _S_OK,
)
from .tsf_types import (
    TS_E_INVALIDPOINT as _TS_E_INVALIDPOINT,
)
from .tsf_types import (
    TS_E_INVALIDPOS as _TS_E_INVALIDPOS,
)
from .tsf_types import (
    TS_E_NOLAYOUT as _TS_E_NOLAYOUT,
)
from .tsf_types import (
    TS_E_NOLOCK as _TS_E_NOLOCK,
)
from .tsf_types import (
    TS_VIEW_COOKIE as _TS_VIEW_COOKIE,
)
from .tsf_types import (
    hresult as _hresult,
)


@dataclass(slots=True)
class _TextExtResolution:
    request_start: int
    request_end: int
    active_start: int
    active_end: int
    resolved_start: int
    resolved_end: int
    raw_screen_rect: tuple[int, int, int, int] | None = None
    preserve_fallback_rect: bool = False


class _TextStoreLayoutMixin(_TextStoreStateBase):
    def _range_rect(self, start: int, end: int) -> tuple[int, int, int, int] | None:
        provider = self._layout.range_rect_provider
        if provider is None:
            return None
        return provider(start, end)

    def _text_ext_resolution_targets_active_anchor(self, resolution: _TextExtResolution) -> bool:
        return range_targets_anchor(
            request_start=resolution.request_start,
            request_end=resolution.request_end,
            anchor_start=resolution.active_start,
            anchor_end=resolution.active_end,
        )

    def _can_use_fallback_text_rect(
        self,
        resolution: _TextExtResolution,
        fallback_text_rect: tuple[int, int, int, int] | None,
    ) -> bool:
        if fallback_text_rect is None:
            return False
        return self._text_ext_resolution_targets_active_anchor(resolution)

    def _resolve_collapsed_text_ext_range(
        self,
        *,
        request_start: int,
        active_start: int,
        active_end: int,
        text_len: int,
    ) -> tuple[int, int] | None:
        if active_start < active_end and active_start <= request_start <= active_end:
            if request_start < active_end:
                return request_start, request_start + 1
            if request_start > active_start:
                return request_start - 1, request_start
            return active_start, active_end
        if request_start > 0:
            return request_start - 1, request_start
        if request_start < text_len:
            return request_start, request_start + 1
        return None

    @staticmethod
    def _resolve_newline_caret_text_ext_range(
        *,
        text: str,
        request_start: int,
        request_end: int,
        active_start: int,
        active_end: int,
    ) -> tuple[int, int] | None:
        if active_start != active_end:
            return None
        text_len = len(text)
        if request_start == request_end:
            if 0 <= request_start < text_len and text[request_start] == "\n" and active_start == request_start + 1:
                return active_start, active_end
            return None
        if request_end != request_start + 1:
            return None
        if 0 <= request_start < text_len and text[request_start] == "\n" and active_start == request_end:
            return active_start, active_end
        return None

    def _resolve_collapsed_text_ext_screen_rect(
        self,
        *,
        request_start: int,
        request_end: int,
        resolved_start: int,
        resolved_end: int,
        screen_rect: tuple[int, int, int, int],
    ) -> tuple[int, int, int, int]:
        if request_start != request_end:
            return screen_rect
        left, top, right, bottom = screen_rect
        if resolved_start == request_start and resolved_end == request_start + 1:
            return left, top, left + 1, bottom
        if resolved_start + 1 == request_end and resolved_end == request_end:
            return right, top, right + 1, bottom
        return screen_rect

    def _get_acp_from_point(
        self,
        _: c_void_p,
        vc_view: int,
        point: c_void_p,
        dw_flags: int,
        pacp: c_void_p,
    ) -> int:
        if not self._has_read_lock():
            return _hresult(_TS_E_NOLOCK)
        if int(vc_view) != _TS_VIEW_COOKIE or not point or not pacp:
            return _hresult(_E_INVALIDARG)
        point_value = _read_point(point)
        if point_value is None:
            return _hresult(_E_INVALIDARG)
        snapshot = self._snapshot()
        anchor_start, anchor_end = self._active_anchor_range(snapshot)
        raw_text_ext_rect = self._range_rect(anchor_start, anchor_end) or self._layout.text_screen_rect
        if raw_text_ext_rect is None:
            return _hresult(_TS_E_INVALIDPOINT)

        left, top, right, bottom = raw_text_ext_rect
        point_x, point_y = point_value
        is_inside = left <= point_x < right and top <= point_y < bottom
        flags = int(dw_flags)
        use_nearest = bool(flags & _GXFPF_NEAREST)
        round_nearest = bool(flags & _GXFPF_ROUND_NEAREST)
        if not is_inside and not use_nearest:
            return _hresult(_TS_E_INVALIDPOINT)

        resolved_acp = anchor_end
        if anchor_start != anchor_end:
            midpoint_x = (left + right) // 2
            if point_x < midpoint_x:
                resolved_acp = anchor_start
            elif point_x == midpoint_x and round_nearest:
                resolved_acp = anchor_start
        _write_long(pacp, utf16_offset(snapshot.text, resolved_acp))
        return _hresult(_S_OK)

    def _build_text_ext_resolution(
        self,
        *,
        text: str,
        request_start: int,
        request_end: int,
        active_start: int,
        active_end: int,
        fallback_text_rect: tuple[int, int, int, int] | None,
    ) -> tuple[_TextExtResolution | None, int | None]:
        resolution = _TextExtResolution(
            request_start=request_start,
            request_end=request_end,
            active_start=active_start,
            active_end=active_end,
            resolved_start=request_start,
            resolved_end=request_end,
        )
        newline_range = self._resolve_newline_caret_text_ext_range(
            text=text,
            request_start=request_start,
            request_end=request_end,
            active_start=active_start,
            active_end=active_end,
        )
        if newline_range is not None:
            resolution.resolved_start, resolution.resolved_end = newline_range
            return resolution, None
        if request_start != request_end:
            return resolution, None
        collapsed_range = self._resolve_collapsed_text_ext_range(
            request_start=request_start,
            active_start=active_start,
            active_end=active_end,
            text_len=len(text),
        )
        if collapsed_range is not None:
            resolution.resolved_start, resolution.resolved_end = collapsed_range
            return resolution, None
        if self._can_use_fallback_text_rect(resolution, fallback_text_rect):
            resolution.raw_screen_rect = fallback_text_rect
            resolution.preserve_fallback_rect = True
            return resolution, None
        return None, _hresult(_TS_E_NOLAYOUT)

    def _resolve_text_ext_screen_rect(
        self,
        resolution: _TextExtResolution,
        *,
        fallback_text_rect: tuple[int, int, int, int] | None,
    ) -> tuple[_TextExtResolution | None, int | None]:
        if resolution.raw_screen_rect is None:
            resolution.raw_screen_rect = self._range_rect(resolution.resolved_start, resolution.resolved_end)
        if resolution.raw_screen_rect is None and resolution.request_start == resolution.request_end:
            self._apply_collapsed_text_ext_fallback(resolution)
        self._apply_active_range_text_ext_fallback(resolution)
        if resolution.raw_screen_rect is None and self._can_use_fallback_text_rect(resolution, fallback_text_rect):
            resolution.raw_screen_rect = fallback_text_rect
            resolution.preserve_fallback_rect = True
        if resolution.raw_screen_rect is None and resolution.request_start == resolution.request_end:
            return None, _hresult(_TS_E_NOLAYOUT)
        if resolution.raw_screen_rect is None:
            return None, _hresult(_TS_E_NOLAYOUT)
        if resolution.request_start == resolution.request_end and not resolution.preserve_fallback_rect:
            resolution.raw_screen_rect = self._resolve_collapsed_text_ext_screen_rect(
                request_start=resolution.request_start,
                request_end=resolution.request_end,
                resolved_start=resolution.resolved_start,
                resolved_end=resolution.resolved_end,
                screen_rect=resolution.raw_screen_rect,
            )
        return resolution, None

    def _apply_active_range_text_ext_fallback(self, resolution: _TextExtResolution) -> None:
        if resolution.raw_screen_rect is not None or resolution.request_start == resolution.request_end:
            return
        if not self._text_ext_resolution_targets_active_anchor(resolution):
            return
        resolution.raw_screen_rect = self._range_rect(resolution.active_start, resolution.active_end)

    def _apply_collapsed_text_ext_fallback(self, resolution: _TextExtResolution) -> None:
        if resolution.active_start >= resolution.active_end:
            return
        if not self._text_ext_resolution_targets_active_anchor(resolution):
            return
        active_rect = self._range_rect(resolution.active_start, resolution.active_end)
        if active_rect is None:
            return
        resolution.raw_screen_rect = active_rect

    def _write_text_ext_success(
        self,
        *,
        resolution: _TextExtResolution,
        prc: c_void_p,
        pf_clipped: c_void_p,
    ) -> int:
        raw_screen_rect = resolution.raw_screen_rect
        if raw_screen_rect is None:
            return _hresult(_TS_E_NOLAYOUT)
        text_ext_rect = _tsf_geometry.resolve_text_ext_anchor_rect(raw_screen_rect)
        _write_rect(prc, text_ext_rect)
        if pf_clipped:
            _write_bool(pf_clipped, False)
        return _hresult(_S_OK)

    def _get_text_ext(
        self,
        _: c_void_p,
        vc_view: int,
        acp_start: int,
        acp_end: int,
        prc: c_void_p,
        pf_clipped: c_void_p,
    ) -> int:
        if not self._has_read_lock():
            return _hresult(_TS_E_NOLOCK)
        if int(vc_view) != _TS_VIEW_COOKIE or not prc:
            return _hresult(_E_INVALIDARG)
        snapshot = self._snapshot()
        normalized = _normalize_text_range(
            start=int(acp_start), end=int(acp_end), text_len=utf16_offset(snapshot.text, len(snapshot.text))
        )
        if normalized is None:
            return _hresult(_TS_E_INVALIDPOS)
        request_start, request_end = python_range_from_utf16(
            snapshot.text, normalized[0], normalized[1] - normalized[0]
        )
        active_start, active_end = self._active_anchor_range(snapshot)
        resolution, failure = self._build_text_ext_resolution(
            text=snapshot.text,
            request_start=request_start,
            request_end=request_end,
            active_start=active_start,
            active_end=active_end,
            fallback_text_rect=self._layout.text_screen_rect,
        )
        if failure is not None or resolution is None:
            return _hresult(_TS_E_NOLAYOUT) if failure is None else failure
        resolution, failure = self._resolve_text_ext_screen_rect(
            resolution,
            fallback_text_rect=self._layout.text_screen_rect,
        )
        if failure is not None or resolution is None:
            return _hresult(_TS_E_NOLAYOUT) if failure is None else failure
        return self._write_text_ext_success(resolution=resolution, prc=prc, pf_clipped=pf_clipped)

    def _get_screen_ext(self, _: c_void_p, vc_view: int, prc: c_void_p) -> int:
        if not self._has_read_lock():
            return _hresult(_TS_E_NOLOCK)
        if int(vc_view) != _TS_VIEW_COOKIE or not prc:
            return _hresult(_E_INVALIDARG)
        hwnd = self._layout.hwnd
        view_screen_rect = self._layout.view_screen_rect
        if view_screen_rect is not None:
            _write_rect(prc, view_screen_rect)
            return _hresult(_S_OK)
        user32 = get_user32()
        if hwnd is not None and user32 is not None:
            rect = RECT()
            client_to_screen = cast(Callable[[wintypes.HWND, object], bool], user32.ClientToScreen)
            get_client_rect = cast(Callable[[wintypes.HWND, object], bool], user32.GetClientRect)
            if bool(get_client_rect(wintypes.HWND(hwnd), byref(rect))):
                top_left = POINT(rect.left, rect.top)
                bottom_right = POINT(rect.right, rect.bottom)
                if bool(client_to_screen(wintypes.HWND(hwnd), byref(top_left))) and bool(
                    client_to_screen(wintypes.HWND(hwnd), byref(bottom_right))
                ):
                    resolved_rect = (top_left.x, top_left.y, bottom_right.x, bottom_right.y)
                    _write_rect(prc, resolved_rect)
                    return _hresult(_S_OK)
        resolved_rect = (0, 0, 0, 0) if view_screen_rect is None else view_screen_rect
        _write_rect(prc, resolved_rect)
        return _hresult(_S_OK)

    def _get_wnd(self, _: c_void_p, vc_view: int, phwnd: c_void_p) -> int:
        if int(vc_view) != _TS_VIEW_COOKIE or not phwnd:
            return _hresult(_E_INVALIDARG)
        hwnd = self._layout.hwnd
        _write_hwnd(phwnd, 0 if hwnd is None else int(hwnd))
        return _hresult(_S_OK)


__all__ = ["_TextStoreLayoutMixin"]
