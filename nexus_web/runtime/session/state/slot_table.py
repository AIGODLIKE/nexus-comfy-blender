"""Bridge slot table owned by the Web session store."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from ....contracts.session import WebSlotInfo, WebSlotStatus


@dataclass(frozen=True, slots=True)
class SlotLease:
    session_id: str
    slot_id: int


@dataclass(slots=True)
class _SlotRecord:
    slot_id: int
    status: WebSlotStatus
    session_id: str | None = None
    message: str = "Web slot is empty."


class WebSlotTable:
    def __init__(self, *, max_slots: int) -> None:
        self._max_slots = max(1, max_slots)
        self._slots = _new_slots(self._max_slots)
        self._quarantined_slot_ids: set[int] = set()

    @property
    def max_slots(self) -> int:
        return self._max_slots

    def configure_max_slots(self, max_slots: int) -> None:
        normalized = max(1, max_slots)
        if normalized == self._max_slots:
            return
        if self.occupied_count() > 0:
            return
        self._max_slots = normalized
        self._slots = _new_slots(self._max_slots)

    def reserve(
        self,
        session_id: str,
        *,
        unavailable_slot_ids: Collection[int] = (),
    ) -> SlotLease | None:
        slot = self._next_empty_slot(unavailable_slot_ids)
        if slot is None:
            return None
        slot.status = WebSlotStatus.STARTING
        slot.session_id = session_id
        slot.message = "Web slot reservation is starting."
        return SlotLease(session_id=session_id, slot_id=slot.slot_id)

    def mark_running(self, lease: SlotLease) -> WebSlotInfo | None:
        slot = self._slot_for_lease(lease)
        if slot is None:
            return None
        slot.status = WebSlotStatus.RUNNING
        slot.message = "Web slot is reserved for a Web session."
        return _snapshot_slot(slot)

    def release(self, lease: SlotLease) -> WebSlotInfo | None:
        slot = self._slot_for_lease(lease)
        if slot is None:
            return None
        slot.status = WebSlotStatus.STOPPING
        slot.message = "Stopping Web slot reservation."
        slot.session_id = None
        slot.status = WebSlotStatus.STOPPED
        slot.message = "Web slot reservation stopped."
        return _snapshot_slot(slot)

    def fault(self, lease: SlotLease, message: str) -> WebSlotInfo | None:
        slot = self._slot_for_lease(lease)
        if slot is None:
            return None
        slot.status = WebSlotStatus.FAULTED
        slot.message = message
        faulted = _snapshot_slot(slot)
        slot.session_id = None
        slot.status = WebSlotStatus.STOPPED
        slot.message = "Web slot reservation stopped after helper became unavailable."
        return faulted

    def quarantine(self, lease: SlotLease, message: str) -> WebSlotInfo | None:
        """Permanently remove one unsafe physical slot from this runtime."""

        slot = self._slot_for_lease(lease)
        if slot is None:
            return None
        slot.status = WebSlotStatus.FAULTED
        slot.message = message
        quarantined = _snapshot_slot(slot)
        self._quarantined_slot_ids.add(slot.slot_id)
        slot.session_id = None
        return quarantined

    def snapshot(self, *, slot_id: int | None, session_id: str) -> WebSlotInfo | None:
        if slot_id is None:
            return None
        slot = self._slot_for(slot_id)
        if slot is None or slot.session_id != session_id:
            return None
        return _snapshot_slot(slot)

    def occupied_count(self) -> int:
        return sum(1 for slot in self._slots if slot.session_id is not None)

    def quarantined_count(self) -> int:
        return sum(1 for slot_id in self._quarantined_slot_ids if slot_id < self._max_slots)

    def _next_empty_slot(self, unavailable_slot_ids: Collection[int]) -> _SlotRecord | None:
        reusable_statuses = {
            WebSlotStatus.EMPTY,
            WebSlotStatus.STOPPED,
        }
        for slot in self._slots:
            if (
                slot.slot_id not in unavailable_slot_ids
                and slot.slot_id not in self._quarantined_slot_ids
                and slot.status in reusable_statuses
                and slot.session_id is None
            ):
                return slot
        return None

    def _slot_for_lease(self, lease: SlotLease) -> _SlotRecord | None:
        slot = self._slot_for(lease.slot_id)
        if slot is None or slot.session_id != lease.session_id:
            return None
        return slot

    def _slot_for(self, slot_id: int) -> _SlotRecord | None:
        if 0 <= slot_id < len(self._slots):
            return self._slots[slot_id]
        return None


def _new_slots(max_slots: int) -> tuple[_SlotRecord, ...]:
    return tuple(_SlotRecord(slot_id=slot_id, status=WebSlotStatus.EMPTY) for slot_id in range(max_slots))


def _snapshot_slot(slot: _SlotRecord) -> WebSlotInfo:
    return WebSlotInfo(
        slot_id=slot.slot_id,
        status=slot.status,
        message=slot.message,
    )
