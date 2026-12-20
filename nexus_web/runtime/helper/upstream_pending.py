"""Bounded host ownership and consumption receipts for upstream events."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from ...cef.page_data import page_transport_now
from ..webui.helper_event import WebUIHelperEvent


@dataclass(frozen=True, slots=True)
class UpstreamReceipt:
    sequence: int
    status: int


@dataclass(slots=True)
class _Flight:
    sequence: int
    consumed: bool = False


@dataclass(slots=True)
class _Pending:
    event: WebUIHelperEvent
    size: int
    at: float


def _business(item: _Pending) -> bool:
    return item.event.kind in {"ordered", "latest"}


class UpstreamChannelError(RuntimeError):
    """The shared channel can no longer be consumed safely."""


class UpstreamPending:
    def __init__(self, *, clock: Callable[[], float] = page_transport_now) -> None:
        self._clock = clock
        self._pages: dict[str, list[_Pending]] = {}
        self._flights: dict[str, deque[_Flight]] = {}
        self._feedback: dict[str, UpstreamReceipt] = {}
        self._failures: dict[int, UpstreamReceipt] = {}
        self._failed_surfaces: set[str] = set()

    def can_drain(self, capacity: int) -> bool:
        entries = [entry for page in self._pages.values() for entry in page]
        return (
            len(entries) < 128
            and sum(entry.size for entry in entries) <= 8 * 1024 * 1024 - capacity
            and len(self._feedback) + len(self._failures) < 256
        )

    def _track(self, event: WebUIHelperEvent) -> None:
        token = event.context_token or ""
        if not token:
            return
        total = sum(len(flights) for flights in self._flights.values())
        flights = self._flights.setdefault(token, deque())
        if total >= 96 or len(flights) >= 16:
            raise UpstreamChannelError("Upstream receipt reservations exceeded.")
        flights.append(_Flight(event.sequence))

    def _settle(self, event: WebUIHelperEvent) -> None:
        token = event.context_token or ""
        if event.kind not in {"ordered", "latest"} or not token:
            self.settle_native(event.sequence)
            return
        flights = self._flights[token]
        for flight in flights:
            if flight.sequence == event.sequence:
                flight.consumed = True
                break
        while flights and flights[0].consumed:
            self._check_feedback_capacity(new=token not in self._feedback)
            self._feedback[token] = UpstreamReceipt(flights.popleft().sequence, 0)
        if not flights:
            del self._flights[token]

    def settle_native(self, sequence: int, *, failed: bool = False) -> None:
        if failed:
            self._check_feedback_capacity(new=sequence not in self._failures)
            self._failures[sequence] = UpstreamReceipt(sequence, 3)
            return
        self._check_feedback_capacity(new=f"native:{sequence}" not in self._feedback)
        self._feedback[f"native:{sequence}"] = UpstreamReceipt(sequence, 2)

    def reject(self, sequence: int, surface: str, *, native: bool, remember: bool = True) -> None:
        self._check_feedback_capacity(new=sequence not in self._failures)
        self._failures[sequence] = UpstreamReceipt(sequence, 3 if native else 1)
        self.forget_surface(surface)
        if remember:
            self._failed_surfaces.add(surface)

    def _check_feedback_capacity(self, *, new: bool) -> None:
        if new and len(self._feedback) + len(self._failures) >= 256:
            raise UpstreamChannelError("Upstream feedback reservations exceeded.")

    def append(self, event: WebUIHelperEvent, *, size: int, deadline_ms: int | None = None) -> None:
        surface = event.surface_id
        if not surface:
            raise UpstreamChannelError("Missing upstream surface identity.")
        business = event.kind in {"ordered", "latest"}
        if business:
            self._track(event)
        if deadline_ms is not None and self._clock() * 1000 >= deadline_ms:
            self._settle(event)
            self.reject(event.sequence, surface, native=not business)
            return
        if surface in self._failed_surfaces:
            self._settle(event)
            return
        page = self._pages.setdefault(surface, [])
        if len(self._pages) > 12:
            raise UpstreamChannelError("Upstream page admission exceeded.")
        at, position = self._replace_pending(page, event)
        if deadline_ms is not None:
            at = min(at, deadline_ms / 1000 - 5)
        if not self._fits(event, size):
            self._settle(event)
            self.reject(event.sequence, surface, native=not business)
            return
        entry = _Pending(event, size, at)
        if position is None:
            page.append(entry)
        else:
            page.insert(position, entry)

    def _replace_pending(self, page: list[_Pending], event: WebUIHelperEvent) -> tuple[float, int | None]:
        at = self._clock()
        for old in reversed(page):
            same_key = old.event.context_token == event.context_token and old.event.coalesce_key == event.coalesce_key
            if event.kind in {"ordered", "latest"} and old.event.kind == "ordered" and same_key:
                break
            if (event.kind == "latest" and old.event.kind == "latest" and same_key) or (
                event.kind == "browser_state" and old.event.kind == event.kind
            ):
                at = old.at
                position = page.index(old)
                page.remove(old)
                self._settle(old.event)
                return at, position
        return at, None

    def _fits(self, event: WebUIHelperEvent, size: int) -> bool:
        page = self._pages[event.surface_id or ""]
        business = event.kind in {"ordered", "latest"}
        selected = [item for item in page if _business(item) == business]
        if not self._page_size_fits(selected, size, business=business):
            return False
        entries = [item for pending in self._pages.values() for item in pending]
        if len(entries) >= 128 or sum(item.size for item in entries) + size > 8 * 1024 * 1024:
            return False
        return (
            self._business_fits(event, page, selected)
            if business
            else sum(not _business(item) for item in entries) < 32
        )

    def _page_size_fits(self, entries: list[_Pending], size: int, *, business: bool) -> bool:
        count_limit = 16 if business else 4
        byte_limit = 1024 * 1024 if business else 256 * 1024
        return len(entries) < count_limit and sum(item.size for item in entries) + size <= byte_limit

    def _business_fits(self, event: WebUIHelperEvent, page: list[_Pending], selected: list[_Pending]) -> bool:
        keys = {(item.event.context_token, item.event.coalesce_key) for item in page if item.event.kind == "latest"}
        if event.kind == "latest" and len(keys | {(event.context_token, event.coalesce_key)}) > 8:
            return False
        charge = 48 + sum(max(0, sum(_business(item) for item in pending) - 4) for pending in self._pages.values())
        return charge + (len(selected) >= 4) <= 96

    def take(self, surface: str) -> tuple[WebUIHelperEvent, ...]:
        self.expire()
        page = self._pages.get(surface, [])
        result: list[WebUIHelperEvent] = []
        size = 0
        while page and len(result) < 16:
            entry = page[0]
            if self._clock() - entry.at >= 5:
                self.reject(entry.event.sequence, surface, native=not _business(entry))
                return ()
            if result and size + entry.size > 256 * 1024:
                break
            page.pop(0)
            size += entry.size
            self._settle(entry.event)
            result.append(entry.event)
        if not page:
            self._pages.pop(surface, None)
        return tuple(result)

    def forget_surface(self, surface: str) -> None:
        for entry in self._pages.pop(surface, []):
            self._settle(entry.event)
        self._failed_surfaces.discard(surface)

    def expire(self) -> None:
        for surface, page in tuple(self._pages.items()):
            expired = next((entry for entry in page if self._clock() - entry.at >= 5), None)
            if expired is not None:
                self.reject(expired.event.sequence, surface, native=expired.event.kind not in {"ordered", "latest"})

    def flush(self, submit: Callable[[tuple[UpstreamReceipt, ...]], bool]) -> bool:
        failures = tuple(self._failures.items())[:16]
        regular = tuple(self._feedback.items())[: 16 - len(failures)]
        receipts = tuple(receipt for _, receipt in (*failures, *regular))
        if receipts and submit(receipts):
            for sequence, _ in failures:
                del self._failures[sequence]
            for token, _ in regular:
                del self._feedback[token]
            return True
        return False

    def reset(self) -> None:
        self._pages.clear()
        self._flights.clear()
        self._feedback.clear()
        self._failures.clear()
        self._failed_surfaces.clear()

    def feedback_pending(self) -> bool:
        return bool(self._feedback or self._failures)
