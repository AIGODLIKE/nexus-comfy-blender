"""Helper event readback state for the upstream channel."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from typing import cast

from ..availability.package.metadata import CURRENT_WEB_PROTOCOL
from ..input.cursor import WebCursorIntent, parse_cursor_event_payload
from ..input.ime.commands import WebIMEViewportRect, WebIMEViewportRectSource
from ..input.ime.readback import parse_ime_viewport_rect_payload
from ..webui.helper_event import (
    MAX_WEBUI_EVENT_PAYLOAD_BYTES,
    WebUIHelperEvent,
    parse_popup_rect_payload,
    valid_page_message_key,
)
from .frame_ready import HelperFrameReady
from .upstream import UPSTREAM_CHANNEL_BRIDGE, UPSTREAM_CHANNEL_WEBUI, HostUpstreamChannel, UpstreamRawEvent
from .upstream_pending import UpstreamChannelError, UpstreamPending, UpstreamReceipt

_IMERectCacheKey = tuple[str, tuple[WebIMEViewportRectSource, ...]]
_IMEBySource = dict[WebIMEViewportRectSource, WebIMEViewportRect]


def _new_sequence_map() -> dict[str, int]:
    return {}


def _valid_native_context(value: dict[str, object], surface_id: str) -> bool:
    identifiers = (value.get("documentId"), value.get("contextToken"), value.get("frameId"))
    if not all(_valid_context_identifier(item) for item in identifiers):
        return False
    url = value.get("url")
    return (
        value.get("sessionId") == surface_id
        and isinstance(url, str)
        and bool(url)
        and type(value.get("trusted")) is bool
        and _positive_native_integer(value.get("browserId"))
        and _positive_native_integer(value.get("pageGeneration"))
        and type(value.get("runtimeProtocol")) is int
        and value.get("runtimeProtocol") == CURRENT_WEB_PROTOCOL
    )


def _positive_native_integer(value: object) -> bool:
    return type(value) is int and 0 < value < 2**64


def _valid_context_identifier(value: object) -> bool:
    try:
        return isinstance(value, str) and 0 < len(value.encode("utf-8")) <= 128 and "\0" not in value
    except UnicodeEncodeError:
        return False


def _valid_reliable_native_payload(kind: str, payload: str, surface_id: str) -> bool:
    if kind == "popup_rect":
        return parse_popup_rect_payload(payload)[0]
    try:
        value = json.loads(base64.b64decode(payload, validate=True).decode("utf-8"))
    except (ValueError, RecursionError):
        return False
    if not isinstance(value, dict):
        return False
    return kind not in {"context_created", "context_released"} or _valid_native_context(
        cast(dict[str, object], value), surface_id
    )


def _context_bound_object(payload: str, *, kind: str) -> dict[str, object] | None:
    if len(payload.encode("utf-8")) > MAX_WEBUI_EVENT_PAYLOAD_BYTES:
        return None
    try:
        value = json.loads(payload)
    except (json.JSONDecodeError, RecursionError):
        return None
    if not isinstance(value, dict):
        return None
    payload_object = cast(dict[str, object], value)
    expected = {"contextToken", "payload", "key", "deadline"} if kind != "text_focus" else {"contextToken", "payload"}
    if payload_object.keys() != expected:
        return None
    return payload_object


def _unwrap_context_bound_payload(payload: str, *, kind: str) -> tuple[str, str, str, int | None] | None:
    payload_object = _context_bound_object(payload, kind=kind)
    if payload_object is None:
        return None
    context_token = payload_object.get("contextToken")
    inner_payload = payload_object.get("payload")
    key = payload_object.get("key", "")
    if not isinstance(context_token, str):
        return None
    if not _valid_context_identifier(context_token):
        return None
    if not isinstance(inner_payload, str) or not inner_payload:
        return None
    if not isinstance(key, str) or not _valid_page_key(key, kind):
        return None
    deadline: int | None = None
    if kind != "text_focus":
        raw_deadline = payload_object.get("deadline")
        if type(raw_deadline) is not int or not 0 < raw_deadline <= 0x7FFFFFFFFFFFFFFF:
            return None
        deadline = raw_deadline
    return context_token, inner_payload, key, deadline


def _valid_page_key(key: str, kind: str) -> bool:
    try:
        return valid_page_message_key(key, require_nonempty=kind == "latest")
    except UnicodeEncodeError:
        return False


class HelperEventReadback:
    """Own upstream read cursor and per-surface pending events."""

    __slots__ = (
        "_ime_latest_by_source",
        "_ime_latest_by_surface",
        "_ime_rect_cache",
        "_cursor_latest_by_surface",
        "_frame_ready_by_surface",
        "_last_sequence_by_surface",
        "_pending",
        "_submit",
        "_failed",
        "_known_surface",
        "_minimum_sequence_by_surface",
        "_delivery_progress",
        "_admit_context",
    )

    def __init__(
        self,
        *,
        submit: Callable[[tuple[UpstreamReceipt, ...]], bool] | None = None,
        failed: Callable[[str], None] | None = None,
        known_surface: Callable[[str], bool] | None = None,
        delivery_progress: Callable[[str, bytes, int], bool] | None = None,
        admit_context: Callable[[WebUIHelperEvent], bool] | None = None,
    ) -> None:
        self._ime_rect_cache: dict[_IMERectCacheKey, WebIMEViewportRect | None] = {}
        self._ime_latest_by_surface: dict[str, WebIMEViewportRect] = {}
        self._ime_latest_by_source: dict[str, _IMEBySource] = {}
        self._cursor_latest_by_surface: dict[str, WebCursorIntent] = {}
        self._frame_ready_by_surface: dict[str, HelperFrameReady] = {}
        self._last_sequence_by_surface = _new_sequence_map()
        self._pending = UpstreamPending()
        self._submit = submit
        self._failed = failed
        self._known_surface = known_surface
        self._minimum_sequence_by_surface: dict[str, int] = {}
        self._delivery_progress = delivery_progress
        self._admit_context = admit_context

    def activate_surface(self, surface_id: str, channel: HostUpstreamChannel | None) -> bool:
        try:
            boundary = 0 if channel is None else channel.published_sequence
        except UpstreamChannelError as exc:
            if self._failed is None:
                raise
            self._failed(str(exc))
            return False
        self.forget_surface(surface_id)
        self._minimum_sequence_by_surface[surface_id] = boundary
        return True

    def read_webui_events(
        self, upstream_channel: HostUpstreamChannel | None, surface_id: str
    ) -> tuple[WebUIHelperEvent, ...]:
        self._drain_upstream(upstream_channel)
        pending = self._pending.take(surface_id)
        self._flush_feedback()
        return pending

    def read_ime_viewport_rect(
        self,
        upstream_channel: HostUpstreamChannel | None,
        surface_id: str,
        *,
        source_preference: tuple[WebIMEViewportRectSource, ...] = (),
    ) -> WebIMEViewportRect | None:
        self._drain_upstream(upstream_channel)
        cache_key = (surface_id, source_preference)
        try:
            return self._ime_rect_cache[cache_key]
        except KeyError:
            pass
        rect = self._select_ime_rect(surface_id, source_preference)
        self._ime_rect_cache[cache_key] = rect
        return rect

    def read_cursor_intent(
        self,
        upstream_channel: HostUpstreamChannel | None,
        surface_id: str,
    ) -> WebCursorIntent | None:
        self._drain_upstream(upstream_channel)
        return self._cursor_latest_by_surface.get(surface_id)

    def take_frame_ready(
        self,
        upstream_channel: HostUpstreamChannel | None,
        surface_id: str,
    ) -> HelperFrameReady | None:
        self._drain_upstream(upstream_channel)
        return self._frame_ready_by_surface.pop(surface_id, None)

    def forget_surface(self, surface_id: str) -> None:
        self._minimum_sequence_by_surface.pop(surface_id, None)
        self._pending.forget_surface(surface_id)
        self._last_sequence_by_surface.pop(surface_id, None)
        self._cursor_latest_by_surface.pop(surface_id, None)
        self._frame_ready_by_surface.pop(surface_id, None)
        self._ime_latest_by_surface.pop(surface_id, None)
        self._ime_latest_by_source.pop(surface_id, None)
        self._forget_ime_rect_cache(surface_id)
        self._flush_feedback()

    def reset(self) -> None:
        self._minimum_sequence_by_surface.clear()
        self._ime_rect_cache.clear()
        self._ime_latest_by_surface.clear()
        self._ime_latest_by_source.clear()
        self._cursor_latest_by_surface.clear()
        self._frame_ready_by_surface.clear()
        self._last_sequence_by_surface.clear()
        self._pending.reset()

    def _drain_upstream(self, upstream_channel: HostUpstreamChannel | None) -> None:
        if upstream_channel is None:
            return
        try:
            self._drain_bounded(upstream_channel)
        except UpstreamChannelError as exc:
            if self._failed is None:
                raise
            self._failed(str(exc))

    def _drain_bounded(self, channel: HostUpstreamChannel) -> None:
        self._pending.expire()
        self._flush_feedback()
        spent = 0
        for _ in range(16):
            if spent + channel.payload_capacity > 256 * 1024 or not self._pending.can_drain(channel.payload_capacity):
                break
            events = channel.drain(max_events=1)
            if not events:
                break
            raw = events[0]
            spent += len(raw.payload)
            self._accept_upstream_event(raw, epoch=channel.epoch)
        self._flush_feedback()

    def _accept_upstream_event(self, raw: UpstreamRawEvent, *, epoch: int) -> None:
        if raw.logical_channel == UPSTREAM_CHANNEL_WEBUI and raw.kind == "page_data_progress":
            accepted = self._delivery_progress is not None and self._delivery_progress(
                raw.surface_id, raw.payload, epoch
            )
            self._pending.settle_native(raw.sequence, failed=not accepted)
            return
        if raw.sequence <= self._minimum_sequence_by_surface.get(raw.surface_id, 0) or (
            self._known_surface is not None and not self._known_surface(raw.surface_id)
        ):
            self._pending.reject(
                raw.sequence, raw.surface_id, native=raw.kind not in {"ordered", "latest"}, remember=False
            )
            return
        if raw.logical_channel == UPSTREAM_CHANNEL_WEBUI:
            self._accept_webui_raw_event(raw.sequence, raw.surface_id, raw.kind, raw.payload, helper_epoch=epoch)
        elif raw.logical_channel == UPSTREAM_CHANNEL_BRIDGE:
            self._accept_bridge_raw_event(raw.sequence, raw.surface_id, raw.payload)
            self._pending.settle_native(raw.sequence)

    def maintain(self, channel: HostUpstreamChannel | None) -> None:
        self._drain_upstream(channel)

    def feedback_pending(self) -> bool:
        return self._pending.feedback_pending()

    def _flush_feedback(self) -> None:
        if self._submit is not None:
            for _ in range(16):
                if not self._pending.flush(self._submit):
                    break

    def _accept_webui_raw_event(
        self,
        sequence: int,
        surface_id: str,
        kind: str,
        payload: bytes,
        *,
        helper_epoch: int,
    ) -> None:
        if self._accept_cached_webui_event(sequence, surface_id, kind, payload, helper_epoch=helper_epoch):
            return
        if kind not in {
            "page_translation",
            "browser_state",
            "context_created",
            "context_released",
            "latest",
            "ordered",
            "popup_rect",
            "resource_reject",
            "text_focus",
        }:
            self._pending.reject(sequence, surface_id, native=True)
            return
        try:
            payload_text = payload.decode("utf-8")
        except UnicodeDecodeError:
            self._pending.reject(sequence, surface_id, native=kind not in {"ordered", "latest"})
            return
        context_token: str | None = None
        deadline: int | None = None
        coalesce_key = ""
        if kind in {"latest", "ordered", "text_focus"}:
            unwrapped = _unwrap_context_bound_payload(payload_text, kind=kind)
            if unwrapped is None:
                self._pending.reject(sequence, surface_id, native=kind == "text_focus")
                return
            context_token, payload_text, coalesce_key, deadline = unwrapped
        if kind in {
            "context_created",
            "context_released",
            "popup_rect",
            "resource_reject",
            "text_focus",
        } and not _valid_reliable_native_payload(kind, payload_text, surface_id):
            self._pending.reject(sequence, surface_id, native=True)
            return
        event = WebUIHelperEvent(
            sequence=sequence,
            kind=kind,
            payload=payload_text,
            surface_id=surface_id,
            helper_epoch=int(helper_epoch),
            context_token=context_token,
            coalesce_key=coalesce_key,
        )
        if not self._accept_sequence(sequence, surface_id):
            return
        if kind == "context_created":
            self._pending.forget_surface(surface_id)
            if self._admit_context is not None and not self._admit_context(event):
                self._pending.reject(sequence, surface_id, native=True)
                return
        self._pending.append(event, size=len(payload), deadline_ms=deadline)

    def _accept_cached_webui_event(
        self, sequence: int, surface_id: str, kind: str, payload: bytes, *, helper_epoch: int
    ) -> bool:
        if kind == "frame_ready":
            self._pending.settle_native(sequence)
            try:
                frame_sequence = int(payload.decode("ascii"), 10)
            except (UnicodeDecodeError, ValueError):
                return True
            if not 0 <= frame_sequence <= 0xFFFFFFFF or not self._accept_sequence(sequence, surface_id):
                return True
            self._frame_ready_by_surface[surface_id] = HelperFrameReady(
                frame_sequence=frame_sequence,
                helper_epoch=int(helper_epoch),
            )
            return True
        if kind == "cursor":
            self._pending.settle_native(sequence)
            if not self._accept_sequence(sequence, surface_id):
                return True
            self._cursor_latest_by_surface[surface_id] = parse_cursor_event_payload(
                payload,
                sequence=sequence,
                surface_id=surface_id,
            )
            return True
        return False

    def _accept_bridge_raw_event(self, sequence: int, surface_id: str, payload: bytes) -> None:
        try:
            payload_text = payload.decode("utf-8")
        except UnicodeDecodeError:
            return
        rect = parse_ime_viewport_rect_payload(payload_text, sequence=sequence, surface_id=surface_id)
        if rect is None:
            return
        self._ime_latest_by_surface[surface_id] = rect
        self._ime_latest_by_source.setdefault(surface_id, {})[rect.source] = rect
        self._forget_ime_rect_cache(surface_id)

    def _select_ime_rect(
        self,
        surface_id: str,
        source_preference: tuple[WebIMEViewportRectSource, ...],
    ) -> WebIMEViewportRect | None:
        if not source_preference:
            return self._ime_latest_by_surface.get(surface_id)
        source_map = self._ime_latest_by_source.get(surface_id, {})
        for source in source_preference:
            rect = source_map.get(source)
            if rect is not None:
                return rect
        return self._ime_latest_by_surface.get(surface_id)

    def _accept_sequence(self, sequence: int, surface_id: str) -> bool:
        previous = self._last_sequence_by_surface.get(surface_id, 0)
        if sequence <= previous:
            return False
        self._last_sequence_by_surface[surface_id] = sequence
        return True

    def _forget_ime_rect_cache(self, surface_id: str) -> None:
        for cache_key in tuple(self._ime_rect_cache):
            if cache_key[0] == surface_id:
                self._ime_rect_cache.pop(cache_key, None)


__all__ = ["HelperEventReadback"]
