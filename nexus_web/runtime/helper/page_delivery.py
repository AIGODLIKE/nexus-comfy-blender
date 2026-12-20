"""Bounded host ownership of page deliveries until actual dispatch receipts."""

from __future__ import annotations

import base64
import json
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import cast

from ...cef.page_data import (
    PAGE_DATA_MAX_BYTES,
    PAGE_DATA_MAX_ITEM_BYTES,
    PAGE_DATA_MAX_ITEMS,
    PageDataMessage,
    PageDataStatus,
    PageDataTarget,
    PageDataWrite,
    page_transport_now,
)
from ..webui.helper_event import WebUIHelperEvent
from .control_dispatcher import HelperControlDispatcher
from .state import HelperProcessState

_Send = Callable[[str, PageDataTarget, int, tuple[PageDataMessage, ...], int, int], PageDataWrite]


def _pending_entries() -> list[_Pending]:
    return []


def _flight_entries() -> deque[_Flight]:
    return deque()


@dataclass(frozen=True, slots=True)
class _Pending:
    message: PageDataMessage
    end: int
    at: float


@dataclass(frozen=True, slots=True)
class _Flight:
    end: int
    deadline: float


@dataclass(slots=True)
class _Page:
    surface: str
    target: PageDataTarget
    creation: int
    active: bool = True
    failed: bool = False
    admitted: int = 0
    consumed: int = 0
    dispatched: int = 0
    pending: list[_Pending] = field(default_factory=_pending_entries)
    flights: deque[_Flight] = field(default_factory=_flight_entries)


class PageDataOutbox:
    def __init__(self, *, clock: Callable[[], float] = page_transport_now) -> None:
        self._clock = clock
        self._pages: dict[str, _Page] = {}
        self._surfaces: dict[str, str] = {}
        self._reserved: set[str] = set()
        self._last = ""

    def reserve(self, surface: str) -> bool:
        if surface in self._reserved:
            return True
        if len(self._reserved) >= 12 or self._charged() + 2 > 64:
            return False
        self._reserved.add(surface)
        return True

    def admit_context(self, event: WebUIHelperEvent, creation: int | None) -> bool:
        # Readback validated this small native identity before invoking admission.
        value = json.loads(base64.b64decode(event.payload))
        surface = event.surface_id
        if surface is None or creation is None or creation <= 0 or event.helper_epoch is None:
            return False
        if not value["trusted"]:
            self.forget(surface)
            return True
        target = PageDataTarget(value["documentId"], value["contextToken"], event.helper_epoch, value["pageGeneration"])
        return self._page(surface, target, creation) is not None

    def enqueue(
        self, surface: str, target: PageDataTarget, creation: int, messages: tuple[PageDataMessage, ...]
    ) -> PageDataWrite:
        if (
            not 1 <= len(messages) <= PAGE_DATA_MAX_ITEMS
            or sum(len(message.payload) for message in messages) > PAGE_DATA_MAX_BYTES
        ):
            raise ValueError("Page data admission exceeds a single batch.")
        self.expire()
        page = self._pages.get(target.context_token)
        if page is None or (page.surface, page.target, page.creation, self._surfaces.get(surface)) != (
            surface,
            target,
            creation,
            target.context_token,
        ):
            return "stale"
        if page.failed:
            return "write_failed"
        if not page.active:
            return "stale"
        pending, admitted = list(page.pending), page.admitted
        for message in messages:
            old = self._replaceable(pending, message.coalesce_key)
            if old is None:
                admitted += 1
                pending.append(_Pending(message, admitted, self._clock()))
            else:
                entry = pending[old]
                pending[old] = _Pending(message, entry.end, entry.at)
        if not self._pending_fits(page, pending):
            return "would_block"
        page.pending, page.admitted = pending, admitted
        return "accepted"

    def _page(self, surface: str, target: PageDataTarget, creation: int) -> _Page | None:
        old = self._surfaces.get(surface)
        if old != target.context_token:
            self.forget(surface)
        page = self._pages.get(target.context_token)
        if page is not None:
            return page if page.surface == surface and page.target == target and page.creation == creation else None
        if len(self._pages) >= 76 or not self.reserve(surface):
            return None
        page = _Page(surface, target, creation)
        self._pages[target.context_token] = page
        self._surfaces[surface] = target.context_token
        return page

    @staticmethod
    def _replaceable(pending: list[_Pending], key: str) -> int | None:
        if not key:
            return None
        for index in range(len(pending) - 1, -1, -1):
            if not pending[index].message.coalesce_key:
                break
            if pending[index].message.coalesce_key == key:
                return index
        return None

    def _pending_fits(self, page: _Page, pending: list[_Pending]) -> bool:
        if not _pending_page_fits(pending):
            return False
        sizes = 12 * 64 * 1024 + sum(
            _pending_extra(pending if other is page else other.pending) for other in self._pages.values()
        )
        return sizes <= 960 * 1024

    def _flight_available(self, page: _Page) -> bool:
        if len(page.flights) >= 8:
            return False
        if len(page.flights) < 2:
            return True
        future = (12 - len(self._reserved)) * 2
        return self._charged() + future + 1 <= 64

    def _charged(self) -> int:
        bound = {page.surface for page in self._pages.values() if page.active}
        return 2 * len(self._reserved - bound) + sum(
            max(2, len(page.flights)) if page.active else len(page.flights) for page in self._pages.values()
        )

    @staticmethod
    def _batch(page: _Page) -> tuple[_Pending, ...]:
        result: list[_Pending] = []
        size = 0
        for entry in page.pending[:PAGE_DATA_MAX_ITEMS]:
            size += len(entry.message.payload)
            # Leave the command header inside the writer's 64 KiB page basic.
            if size > PAGE_DATA_MAX_BYTES - 1024:
                break
            result.append(entry)
        return tuple(result)

    def _send_batch(self, page: _Page, send: _Send, budget: int) -> int:
        if not page.active or not page.pending or not self._flight_available(page):
            return 0
        batch = self._batch(page)
        cost = sum(len(entry.message.payload) for entry in batch)
        if cost > budget:
            return -1
        deadline = min(entry.at for entry in batch) + 5
        result = send(
            page.surface,
            page.target,
            page.creation,
            tuple(entry.message for entry in batch),
            batch[-1].end,
            int(deadline * 1000),
        )
        if result == "would_block":
            return 0
        if result != "accepted":
            self._fail(page)
            return 0
        del page.pending[: len(batch)]
        page.flights.append(_Flight(batch[-1].end, deadline))
        self._last = page.target.context_token
        return cost

    def pump(self, send: _Send) -> None:
        self.expire()
        tokens = sorted(self._pages)
        tokens = [token for token in tokens if token > self._last] + [token for token in tokens if token <= self._last]
        count, size = 0, 0
        blocked: set[str] = set()
        for _ in range(8):
            for token in tokens:
                if token in blocked:
                    continue
                if count >= 16:
                    return
                cost = self._send_batch(self._pages[token], send, 256 * 1024 - size)
                if cost < 0:
                    return
                if not cost:
                    blocked.add(token)
                else:
                    count, size = count + 1, size + cost

    def pump_control(self, state: HelperProcessState, control: HelperControlDispatcher) -> None:
        config = state.launch_config
        if config is None:
            return

        def send(
            surface: str,
            target: PageDataTarget,
            creation: int,
            messages: tuple[PageDataMessage, ...],
            end: int,
            deadline: int,
        ) -> PageDataWrite:
            result = control.send_page_data(
                config=config,
                surface_id=surface,
                target=target,
                creation_sequence=creation,
                messages=messages,
                delivery_end=end,
                deadline_ms=deadline,
            )
            state.message = result.message
            return (
                "accepted" if result.ok else "would_block" if result.failure_code == "would_block" else "write_failed"
            )

        self.pump(send)

    def progress(self, surface: str, payload: bytes, epoch: int) -> bool:
        progress = _decode_progress(payload)
        if progress is None:
            return False
        page = self._pages.get(progress.context)
        if page is None or not _progress_matches(page, progress, surface, epoch):
            return True
        if not _known_progress(page, progress):
            return True
        self._apply_progress(page, progress)
        if self._surfaces.get(surface) != page.target.context_token and not page.flights:
            del self._pages[page.target.context_token]
        return True

    def _apply_progress(self, page: _Page, progress: _Progress) -> None:
        if progress.status == 1:
            self._fail(page)
        elif progress.status == 2:
            page.active = False
            page.pending.clear()
            if self._surfaces.get(page.surface) == page.target.context_token:
                self._reserved.discard(page.surface)
        if progress.end <= page.consumed:
            return
        if page.active and any(flight.deadline <= self._clock() for flight in page.flights):
            self._fail(page)
        while page.flights and page.flights[0].end <= progress.end:
            page.flights.popleft()
        page.consumed, page.dispatched = progress.end, progress.dispatched

    def checkpoint(self, surface: str, target: PageDataTarget) -> int:
        page = self._pages.get(target.context_token)
        return page.admitted if page is not None and page.surface == surface and page.target == target else 0

    def status(self, surface: str, target: PageDataTarget, end: int = 0) -> PageDataStatus:
        self.expire()
        page = self._pages.get(target.context_token)
        if page is None:
            return "pending" if end == 0 else "stale"
        if page.target != target or page.surface != surface or self._surfaces.get(surface) != target.context_token:
            return "stale"
        if page.failed:
            return "failed"
        if not page.active:
            return "stale"
        return "dispatched" if end <= page.dispatched else "pending"

    def expire(self) -> None:
        for page in self._pages.values():
            if page.active and (
                any(entry.at + 5 <= self._clock() for entry in page.pending)
                or any(flight.deadline <= self._clock() for flight in page.flights)
            ):
                self._fail(page)

    def _fail(self, page: _Page) -> None:
        page.active, page.failed = False, True
        page.pending.clear()
        if self._surfaces.get(page.surface) == page.target.context_token:
            self._reserved.discard(page.surface)

    def forget(self, surface: str) -> None:
        self._reserved.discard(surface)
        token = self._surfaces.pop(surface, None)
        page = self._pages.get(token or "")
        if page is not None:
            page.active = False
            page.pending.clear()
            if not page.flights:
                del self._pages[page.target.context_token]

    def reset(self) -> None:
        self._pages.clear()
        self._surfaces.clear()
        self._reserved.clear()
        self._last = ""


@dataclass(frozen=True, slots=True)
class _Progress:
    context: str
    creation: int
    generation: int
    epoch: int
    end: int
    dispatched: int
    status: int


def _pending_page_fits(pending: list[_Pending]) -> bool:
    hosts = [entry for entry in pending if entry.message.route == "host"]
    return (
        len(pending) - len(hosts) <= 32
        and len(hosts) <= 128
        and sum(len(entry.message.payload) for entry in pending) <= 128 * 1024
        and sum(len(entry.message.payload) for entry in hosts) <= 128 * 1024 - PAGE_DATA_MAX_ITEM_BYTES
    )


def _pending_extra(pending: list[_Pending]) -> int:
    actual = sum(len(entry.message.payload) for entry in pending)
    host_size = sum(len(entry.message.payload) for entry in pending if entry.message.route == "host")
    return max(0, max(actual, host_size + PAGE_DATA_MAX_ITEM_BYTES) - 64 * 1024)


def _known_progress(page: _Page, progress: _Progress) -> bool:
    ends = {flight.end for flight in page.flights}
    return (
        progress.end in ends | {page.consumed}
        and progress.dispatched >= page.dispatched
        and progress.dispatched in ends | {page.dispatched}
    )


def _progress_matches(page: _Page, progress: _Progress, surface: str, epoch: int) -> bool:
    return (
        page.surface == surface
        and page.creation == progress.creation
        and page.target.helper_epoch == epoch
        and progress.epoch == epoch
        and page.target.page_generation == progress.generation
    )


def _progress_object(payload: bytes) -> dict[str, object] | None:
    if len(payload) > 1024:
        return None
    try:
        raw: object = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    if not isinstance(raw, dict):
        return None
    value = cast(dict[str, object], raw)
    if set(value) != {"context", "creation", "generation", "epoch", "end", "dispatched", "status"}:
        return None
    context = value["context"]
    if not isinstance(context, str) or not context or "\0" in context:
        return None
    try:
        if len(context.encode("utf-8")) > 128:
            return None
    except UnicodeEncodeError:
        return None
    return value


def _u64(value: object, minimum: int = 1) -> int | None:
    return value if type(value) is int and minimum <= value < 2**64 else None


def _decode_progress(payload: bytes) -> _Progress | None:
    value = _progress_object(payload)
    if value is None:
        return None
    fields = [_u64(value[name]) for name in ("creation", "generation", "epoch", "end")]
    if any(field is None for field in fields):
        return None
    creation, generation, epoch, end = (cast(int, field) for field in fields)
    dispatched, status = _u64(value["dispatched"], 0), _u64(value["status"], 0)
    if not _valid_progress_position(end, dispatched, status):
        return None
    return _Progress(
        cast(str, value["context"]), creation, generation, epoch, end, cast(int, dispatched), cast(int, status)
    )


def _valid_progress_position(end: int, dispatched: int | None, status: int | None) -> bool:
    return dispatched is not None and dispatched <= end and status in (0, 1, 2) and (status != 0 or dispatched == end)
