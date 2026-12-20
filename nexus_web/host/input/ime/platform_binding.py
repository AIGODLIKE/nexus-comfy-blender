"""Host-side adapter bridging the platform IME collection layer to the Web host.

The platform IME backends (``runtime/input/ime/platform``) collect composition and
commit text straight from the system input method. This adapter owns a light
text mirror so platform backends can read a document snapshot, routes collected
text back into the Web host IME command path, and binds/unbinds the platform
backend onto the pointer-focus lifecycle.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from ....contracts.errors import ignore_exception
from ....contracts.platform import is_windows
from ....runtime.input.ime.commands import WebIMEViewportRectSource
from ....runtime.input.ime.platform import (
    IMEBindContext,
    IMECompositionRect,
    IMETextDocumentSnapshot,
    clear_platform_bind_context,
    get_platform_ime,
    prepare_platform_bind_context,
)
from ....runtime.input.ime.text_ranges import range_targets_anchor
from .dispatch import (
    COMPOSITION_RECT_SOURCES,
    COMPOSITION_SEED_RECT_SOURCES,
    IDLE_PROBE_RECT_SOURCES,
    WebHostIMECandidateRect,
    commit_web_host_ime_text,
    refresh_web_host_ime_candidate_rect,
    set_web_host_ime_composition,
)

# The caret rect lives in the CEF page and is measured by an async probe that
# round-trips through the helper over 1-2 frames. The first composition can fire
# before the initial rect arrives, leaving the platform first-rect buffer at its
# (0,0) default -- the candidate window then flashes at the main display's
# bottom-left. On focus we prime the probe and poll briefly so a real rect is
# pre-filled before the user types: focus-to-first-keystroke is human reaction
# time (hundreds of ms), far longer than the probe round-trip. Bounded so a
# focused element without a caret never polls forever; composition takes over
# the moment typing begins.
_CARET_WARMUP_INTERVAL_S = 0.03
_CARET_WARMUP_MAX_TICKS = 12
_TEXTINPUT_DEDUP_TTL_S = 0.5
_POST_COMMIT_BACKTRACK_TOLERANCE_PX = 4.0
_POST_COMMIT_LINE_TOLERANCE_FACTOR = 1.5


def _clamp_index(value: int, text: str) -> int:
    return max(0, min(int(value), len(text)))


def _clamp_range(start: int, end: int, text: str) -> tuple[int, int]:
    clamped_start = _clamp_index(start, text)
    clamped_end = _clamp_index(end, text)
    if clamped_end < clamped_start:
        clamped_end = clamped_start
    return clamped_start, clamped_end


class WebHostIMEBinding:
    """Owns the IME text mirror and bridges platform collection to the Web host.

    Implements the ``IMETextDocumentPort`` surface the platform IME backends read
    from, mirrors the active composition, and routes collected composition or
    commit text into the Web host IME command path.
    """

    _text: str
    _selection_start: int
    _selection_end: int
    _composition_start: int
    _composition_end: int
    _bound_window_ptr: int | None
    _bound_area_pointer: int | None
    _pending_textinput_dedup: str | None
    _pending_textinput_dedup_deadline: float
    _caret_warmup_active: bool
    _caret_warmup_ticks_left: int
    _caret_warmup_cb: Callable[[], float | None] | None
    _post_commit_anchor_pending: bool
    _post_commit_anchor_rect: IMECompositionRect | None
    _last_composition_rect_height: float | None

    def __init__(self) -> None:
        self._text = ""
        self._selection_start = 0
        self._selection_end = 0
        self._composition_start = -1
        self._composition_end = -1
        self._bound_window_ptr = None
        self._bound_area_pointer = None
        self._pending_textinput_dedup = None
        self._pending_textinput_dedup_deadline = 0.0
        self._caret_warmup_active = False
        self._caret_warmup_ticks_left = 0
        self._caret_warmup_cb = None
        self._post_commit_anchor_pending = False
        self._post_commit_anchor_rect = None
        self._last_composition_rect_height = None

    # --- IMETextDocumentPort surface (read by the platform IME backends) ---

    def ime_get_text_snapshot(self) -> IMETextDocumentSnapshot:
        text = self._text
        composition_start, composition_end = self._composition_snapshot_range()
        return IMETextDocumentSnapshot(
            text=text,
            selection_start=self._selection_start,
            selection_end=self._selection_end,
            composition_start=composition_start,
            composition_end=composition_end,
        )

    def ime_get_range_rect(self, *, start: int, end: int) -> IMECompositionRect | None:
        if not self._range_targets_active_anchor(start=start, end=end):
            return None
        return self._composition_rect()

    def ime_set_selection(
        self,
        *,
        start: int,
        end: int,
        refresh_ime_position: bool = True,
    ) -> IMETextDocumentSnapshot:
        self._selection_start = _clamp_index(start, self._text)
        self._selection_end = _clamp_index(end, self._text)
        if refresh_ime_position:
            self._push_composition_rect()
        return self.ime_get_text_snapshot()

    def ime_replace_text_range(
        self,
        *,
        start: int,
        end: int,
        text: str,
        selection_start: int | None = None,
        selection_end: int | None = None,
        refresh_ime_position: bool = True,
    ) -> IMETextDocumentSnapshot:
        replace_start, replace_end = _clamp_range(start, end, self._text)
        next_text = self._text[:replace_start] + text + self._text[replace_end:]
        default_selection = replace_start + len(text)
        self._text = next_text
        self._selection_start = _clamp_index(
            default_selection if selection_start is None else selection_start, next_text
        )
        self._selection_end = _clamp_index(default_selection if selection_end is None else selection_end, next_text)
        self._clear_composition_range()
        snapshot = self.ime_get_text_snapshot()
        self._commit_text(text)
        if text:
            self._begin_post_commit_caret_warmup()
        elif refresh_ime_position:
            self._start_idle_caret_warmup()
        return snapshot

    def ime_apply_composition(
        self,
        *,
        text: str,
        replace_start: int,
        replace_end: int,
        selection_start: int,
        selection_end: int,
        refresh_ime_position: bool = True,
    ) -> IMETextDocumentSnapshot:
        resolved_start, resolved_end = _clamp_range(replace_start, replace_end, self._text)
        next_text = self._text[:resolved_start] + text + self._text[resolved_end:]
        self._text = next_text
        self._selection_start = _clamp_index(selection_start, next_text)
        self._selection_end = _clamp_index(selection_end, next_text)
        if text:
            self._composition_start = resolved_start
            self._composition_end = resolved_start + len(text)
        else:
            self._clear_composition_range()
            self._clear_post_commit_anchor()
        composition_text = self._composition_text()
        selection_from, selection_to = self._composition_relative_selection()
        set_web_host_ime_composition(
            composition_text,
            selection_from=selection_from,
            selection_to=selection_to,
        )
        if refresh_ime_position:
            self._push_composition_rect()
        return self.ime_get_text_snapshot()

    # --- CallbackPorts surface (composition/result delivered by the bridge) ---

    def on_ime_composition(self, text: str) -> None:
        # Composition started: hand caret tracking to the composition's own probe
        # path so the warmup poll never races the sequence gate.
        self._cancel_caret_warmup()
        self._text = text
        self._selection_start = len(text)
        self._selection_end = len(text)
        if text:
            self._composition_start = 0
            self._composition_end = len(text)
        else:
            self._clear_composition_range()
        set_web_host_ime_composition(text, selection_from=len(text), selection_to=len(text))
        self._push_composition_rect()

    def on_ime_result(self, text: str) -> None:
        self._commit(text)

    def ime_cursor_pos(self) -> int:
        return self._selection_end

    # --- raw TEXTINPUT gating (read by host keyboard routing) ---

    def should_block_raw_text_input(self) -> bool:
        ime = get_platform_ime()
        return ime is not None and ime.should_block_raw_text_input()

    def consume_space_key(self, *, pressed: bool) -> bool | None:
        if self._bound_window_ptr is None or not is_windows():
            return None
        from ....runtime.input.ime.platform.windows.service import WindowsIMEService

        return WindowsIMEService().consume_space_key(owner=self, pressed=pressed)

    def consume_enter_key(self, *, pressed: bool, numpad: bool = False) -> bool | None:
        if self._bound_window_ptr is None or not is_windows():
            return None
        from ....runtime.input.ime.platform.windows.service import WindowsIMEService

        return WindowsIMEService().consume_enter_key(owner=self, pressed=pressed, numpad=numpad)

    def consume_deduped_system_textinput(self, char: str) -> bool:
        """Swallow the Blender TEXTINPUT echo of text already committed via IME."""
        pending = self._pending_textinput_dedup
        if not char or pending is None:
            return False
        if time.monotonic() > self._pending_textinput_dedup_deadline:
            self._clear_pending_textinput_dedup()
            return False
        if not pending.startswith(char):
            self._clear_pending_textinput_dedup()
            return False
        remaining = pending[len(char) :]
        if remaining:
            self._pending_textinput_dedup = remaining
        else:
            self._clear_pending_textinput_dedup()
        return True

    # --- focus lifecycle ---

    def bind_focus(self, *, blender_window_ptr: int, area_pointer: int) -> None:
        # Already bound to this exact focus target: a repeated DOWN on the
        # already-focused window must be a no-op. Re-running unbind+rebind would
        # reinstall the platform focus bridge, restart the caret warmup, and -- worst --
        # drop pending commit-echo dedup state, double-inserting the echoed
        # characters of an in-flight IME commit.
        if self._bound_window_ptr == blender_window_ptr and self._bound_area_pointer == area_pointer:
            return
        # Always release any prior binding first: switching directly between two
        # Web windows only fires the pointer focus path (never _blur_focus_state), so the old
        # platform focus bridge must be torn down here before the new one installs.
        self.unbind_focus()
        ime = get_platform_ime()
        if ime is None:
            return
        area_key = (blender_window_ptr, area_pointer)
        bound = False
        try:
            prepare_platform_bind_context(area_key=area_key)
            bound = ime.bind(
                self,
                self.on_ime_result,
                self.on_ime_composition,
                self.ime_cursor_pos,
                bind_context=IMEBindContext(area_key=area_key),
            )
        finally:
            if not bound:
                clear_platform_bind_context(window_ptr=blender_window_ptr)
        if bound:
            self._bound_window_ptr = blender_window_ptr
            self._bound_area_pointer = area_pointer
            self._clear_post_commit_anchor()
            # Seed from the last-known rect (warm on a re-focus), then prime the
            # probe and poll so a fresh rect lands before the first composition.
            self._push_composition_rect()
            self._start_caret_warmup()

    def unbind_focus(self) -> None:
        # Nothing was bound (the common case on every blur/move): skip touching
        # the platform layer so a plain pointer event never imports the platform
        # collection backend.
        if self._bound_window_ptr is None:
            return
        self._cancel_caret_warmup()
        ime = get_platform_ime()
        if ime is not None:
            ime.unbind(self)
        clear_platform_bind_context(window_ptr=self._bound_window_ptr)
        self._bound_window_ptr = None
        self._bound_area_pointer = None
        # Drop any unconsumed commit-echo dedup state: a focus change ends the
        # input session, and a leftover pending string must not swallow the
        # first real keystroke after the next focus.
        self._clear_pending_textinput_dedup()
        self._clear_post_commit_anchor()
        self._last_composition_rect_height = None
        self._clear_mirror()

    # --- internals ---

    def _commit(self, text: str) -> None:
        self._commit_text(text)
        self._clear_mirror()
        if text:
            self._begin_post_commit_caret_warmup()

    def _commit_text(self, text: str) -> None:
        if text:
            commit_web_host_ime_text(text)
            self._queue_pending_textinput_dedup(text)

    def _queue_pending_textinput_dedup(self, text: str) -> None:
        now = time.monotonic()
        pending = None if now > self._pending_textinput_dedup_deadline else self._pending_textinput_dedup
        self._pending_textinput_dedup = text if pending is None else pending + text
        self._pending_textinput_dedup_deadline = now + _TEXTINPUT_DEDUP_TTL_S

    def _clear_pending_textinput_dedup(self) -> None:
        self._pending_textinput_dedup = None
        self._pending_textinput_dedup_deadline = 0.0

    def _clear_mirror(self) -> None:
        self._text = ""
        self._selection_start = 0
        self._selection_end = 0
        self._clear_composition_range()

    def _clear_composition_range(self) -> None:
        self._composition_start = -1
        self._composition_end = -1

    def _has_active_composition(self) -> bool:
        return self._composition_snapshot_range()[0] >= 0

    def _composition_snapshot_range(self) -> tuple[int, int]:
        if self._composition_start < 0 or self._composition_end < self._composition_start:
            return -1, -1
        start, end = _clamp_range(self._composition_start, self._composition_end, self._text)
        return start, end

    def _composition_text(self) -> str:
        start, end = self._composition_snapshot_range()
        if start < 0:
            return ""
        return self._text[start:end]

    def _composition_relative_selection(self) -> tuple[int, int]:
        composition_start, composition_end = self._composition_snapshot_range()
        if composition_start < 0:
            return 0, 0
        composition_text = self._text[composition_start:composition_end]
        selection_from = _clamp_index(self._selection_start - composition_start, composition_text)
        selection_to = _clamp_index(self._selection_end - composition_start, composition_text)
        return selection_from, selection_to

    def _active_anchor_range(self) -> tuple[int, int]:
        composition_start, composition_end = self._composition_snapshot_range()
        if composition_start >= 0:
            return composition_start, composition_end
        return (
            min(self._selection_start, self._selection_end),
            max(self._selection_start, self._selection_end),
        )

    def _range_targets_active_anchor(self, *, start: int, end: int) -> bool:
        request_start, request_end = _clamp_range(start, end, self._text)
        anchor_start, anchor_end = self._active_anchor_range()
        return range_targets_anchor(
            request_start=request_start,
            request_end=request_end,
            anchor_start=anchor_start,
            anchor_end=anchor_end,
        )

    def _composition_rect(self) -> IMECompositionRect | None:
        active_composition = self._has_active_composition()
        source_preference = COMPOSITION_RECT_SOURCES if active_composition else IDLE_PROBE_RECT_SOURCES
        probe = refresh_web_host_ime_candidate_rect(
            request_probe=False,
            source_preference=source_preference,
        )
        rect = self._candidate_to_position_rect(probe.candidate_rect)
        if active_composition and self._post_commit_anchor_pending:
            seed_rect = self._post_commit_anchor_rect or self._post_commit_probe_seed_rect()
            if seed_rect is not None:
                self._post_commit_anchor_rect = seed_rect
                if rect is None or _rect_backtracks_from_post_commit_anchor(rect, seed_rect):
                    return seed_rect
                self._clear_post_commit_anchor()
            elif rect is not None:
                return rect
        if rect is not None or not active_composition:
            return rect
        seed = refresh_web_host_ime_candidate_rect(
            request_probe=False,
            source_preference=COMPOSITION_SEED_RECT_SOURCES,
            consume_sequence_gate=False,
        )
        return self._candidate_to_position_rect(seed.candidate_rect)

    def _push_composition_rect(self) -> bool:
        ime = get_platform_ime()
        if ime is None or self._bound_window_ptr is None:
            return False
        active_composition = self._has_active_composition()
        rect = self._composition_rect()
        if rect is None:
            return False
        ime.set_composition_rect(rect, owner=self)
        if not active_composition and self._post_commit_anchor_pending:
            self._post_commit_anchor_rect = rect
        return True

    def _begin_post_commit_caret_warmup(self) -> None:
        if self._bound_window_ptr is None:
            self._clear_post_commit_anchor()
            return
        self._post_commit_anchor_pending = True
        self._post_commit_anchor_rect = None
        self._start_caret_warmup()

    def _clear_post_commit_anchor(self) -> None:
        self._post_commit_anchor_pending = False
        self._post_commit_anchor_rect = None

    def _post_commit_probe_seed_rect(self) -> IMECompositionRect | None:
        seed = refresh_web_host_ime_candidate_rect(
            request_probe=False,
            source_preference=COMPOSITION_SEED_RECT_SOURCES,
            consume_sequence_gate=False,
        )
        return self._candidate_to_position_rect(seed.candidate_rect)

    def _candidate_to_position_rect(self, candidate: WebHostIMECandidateRect | None) -> IMECompositionRect | None:
        rect = _candidate_to_composition_rect(candidate)
        if rect is None or candidate is None:
            return rect
        source = candidate.viewport_rect.source
        if source == WebIMEViewportRectSource.COMPOSITION:
            self._last_composition_rect_height = rect.height
            return rect
        if source == WebIMEViewportRectSource.PROBE:
            return _rect_with_height(rect, self._last_composition_rect_height)
        return rect

    def _start_idle_caret_warmup(self) -> None:
        if self._bound_window_ptr is not None:
            self._start_caret_warmup()

    # --- caret warmup polling (pre-probe on focus) ---

    def _start_caret_warmup(self) -> None:
        # Re-arm from scratch so a re-focus restarts the bounded poll window.
        self._cancel_caret_warmup()
        self._caret_warmup_ticks_left = _CARET_WARMUP_MAX_TICKS
        self._caret_warmup_active = True
        # Cache one stable bound-method reference: Blender's timer registry
        # matches callbacks by identity, and ``self.method`` yields a fresh
        # object on each access, so is_registered/unregister would otherwise
        # never match what register_timer stored.
        cb = self._caret_warmup_cb
        if cb is None:
            cb = self._on_caret_warmup_tick
            self._caret_warmup_cb = cb
        # Arm the first probe now; each tick consumes its result and re-arms. A
        # single request_probe=True call always reads back before its own probe
        # lands, so arm and consume must straddle two frames.
        self._arm_caret_probe()
        from ....backend import register_timer

        try:
            register_timer(cb, first_interval=_CARET_WARMUP_INTERVAL_S)
        except (RuntimeError, TypeError) as exc:
            # The timer registry can be unavailable (no window manager yet, mid
            # script-reload). The caret warmup is a pre-fill nicety, so swallow the
            # failure here rather than let it propagate up through bind_focus ->
            # pointer focus -> the modal operator, which would cancel the operator and
            # kill all Web input on the focusing click.
            self._caret_warmup_active = False
            ignore_exception(
                "NexusWebHostIME",
                exc,
                "failed to register IME caret warmup timer",
                throttle_key="NexusWebHostIME:caret_warmup_timer",
            )

    def _on_caret_warmup_tick(self) -> float | None:
        # Cancelled (composition started / blurred) or focus released: drop the
        # timer. Checking the flag as well as the binding stops the tick even if
        # a stale registration somehow outlives _cancel_caret_warmup.
        if not self._caret_warmup_active or self._bound_window_ptr is None:
            self._caret_warmup_active = False
            return None
        self._caret_warmup_ticks_left -= 1
        # Consume the rect from the previously armed probe. _push only writes
        # when the fresh rect has actually arrived (None otherwise), so the
        # IDLE-phase buffer never receives a stale or default value.
        if self._push_composition_rect():
            self._caret_warmup_active = False
            return None
        if self._caret_warmup_ticks_left <= 0:
            self._caret_warmup_active = False
            return None
        # Nothing landed yet: re-arm so the next tick has fresh data to read.
        self._arm_caret_probe()
        return _CARET_WARMUP_INTERVAL_S

    def _arm_caret_probe(self) -> None:
        refresh_web_host_ime_candidate_rect(request_probe=True)

    def _cancel_caret_warmup(self) -> None:
        if not self._caret_warmup_active:
            return
        self._caret_warmup_active = False
        cb = self._caret_warmup_cb
        if cb is None:
            return
        from ....backend import is_timer_registered, unregister_timer

        if is_timer_registered(cb):
            unregister_timer(cb)


def _candidate_to_composition_rect(candidate: WebHostIMECandidateRect | None) -> IMECompositionRect | None:
    if candidate is None:
        return None
    has_surface_rect = candidate.surface_width > 0.0 and candidate.surface_height > 0.0
    return IMECompositionRect(
        region_x=candidate.region_x,
        region_y=candidate.region_y,
        x=candidate.x,
        y=candidate.y,
        width=candidate.width,
        height=candidate.height,
        surface_x=candidate.surface_x if has_surface_rect else None,
        surface_y=candidate.surface_y if has_surface_rect else None,
        surface_width=candidate.surface_width if has_surface_rect else None,
        surface_height=candidate.surface_height if has_surface_rect else None,
    )


def _rect_with_height(rect: IMECompositionRect, height: float | None) -> IMECompositionRect:
    if height is None or height <= 0.0 or abs(rect.height - height) < 0.01:
        return rect
    if abs(rect.height - height) > max(2.0, height * 0.25):
        return rect
    return IMECompositionRect(
        region_x=rect.region_x,
        region_y=rect.region_y,
        x=rect.x,
        y=rect.y,
        width=rect.width,
        height=height,
        surface_x=rect.surface_x,
        surface_y=rect.surface_y,
        surface_width=rect.surface_width,
        surface_height=rect.surface_height,
    )


def _rect_backtracks_from_post_commit_anchor(
    rect: IMECompositionRect,
    anchor: IMECompositionRect,
) -> bool:
    line_tolerance = max(1.0, rect.height, anchor.height) * _POST_COMMIT_LINE_TOLERANCE_FACTOR
    if abs(rect.y - anchor.y) > line_tolerance:
        return False
    return rect.x + max(1.0, rect.width) < anchor.x - _POST_COMMIT_BACKTRACK_TOLERANCE_PX


_BINDING = WebHostIMEBinding()


def get_web_host_ime_binding() -> WebHostIMEBinding:
    """Return the per-copy Web host IME binding adapter.

    This is a module-level singleton (one per imported nexus_web copy), not a
    cross-copy shared slot. Its state is the volatile per-keystroke composition
    of the currently focused window, and only one host owns IME focus at a time,
    so a second copy's separate binding is never concurrently driven. The
    genuinely process-shared IME state (native views, keepalives, subclass cache)
    lives in shared slots elsewhere.
    """
    return _BINDING


__all__ = ["WebHostIMEBinding", "get_web_host_ime_binding"]
