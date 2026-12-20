"""Import lease: track published import resources until receipt or expiry.

Lives in ``runtime/webui`` (not ``host``) because it manages the same
resources the ledger owns and revokes through it directly. It must not import
``host`` or ``backend`` (importlinter contract 15), so it uses
``WebResourceBinding`` -- the ledger's own binding type -- rather than the
host-only ``ResourceOperationBinding``.

Main-thread-confined like the ledger itself: a plain in-process dict, no
lock, no background timer. TTL is stored as an absolute ``expires_at_unix``;
the active coordinator sweeps expired leases as a cleanup backstop.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import cast

from ....contracts.errors import RECOVERABLE_EXCEPTIONS
from ....contracts.session import WebSessionInfo
from ....contracts.thread_affinity import assert_main_thread
from ....identity.resolution import shared_namespace
from ....sharing.owner_state import get_or_create_owned_state
from .ledger import WebResourceLedger, get_web_resource_ledger
from .types import DEFAULT_RESOURCE_TTL_SECONDS, WebResourceBinding

_RUNTIME_NAMESPACE = shared_namespace("runtime")
_IMPORT_LEASE_REGISTRY_NAME = "resource_import_lease"

# Import resources live on the ledger's standard data TTL (600s), not the short
# 2-minute upload TTL. The lease and the underlying ledger record must share the
# same lifetime, so this is sourced from the one ledger constant.
IMPORT_LEASE_TTL_SECONDS: float = DEFAULT_RESOURCE_TTL_SECONDS


@dataclass(frozen=True, slots=True)
class ImportLeaseItem:
    """Public snapshot of one leased import item."""

    item_id: str
    resource_id: str
    expires_at_unix: float


@dataclass(frozen=True, slots=True)
class _LeaseEntry:
    """Internal bookkeeping record; never exposed outside this module."""

    item_id: str
    resource_id: str
    import_id: str
    binding: WebResourceBinding
    expires_at_unix: float


def _new_lease_items() -> dict[str, _LeaseEntry]:
    return {}


@dataclass(slots=True)
class ImportLeaseRegistry:
    """Process-shared registry of import items that are not yet releasable."""

    ledger: WebResourceLedger = field(default_factory=get_web_resource_ledger)
    clock: Callable[[], float] = field(default=time.time)
    _items: dict[str, _LeaseEntry] = field(default_factory=_new_lease_items)

    def register_import_lease(
        self,
        *,
        binding: WebResourceBinding,
        import_id: str,
        items: tuple[tuple[str, str], ...],
        now: float | None = None,
    ) -> None:
        """Lease a batch of ``(item_id, resource_id)`` pairs for one import."""

        assert_main_thread("ImportLeaseRegistry", "register_import_lease")
        expires_at = self._resolve_now(now) + IMPORT_LEASE_TTL_SECONDS
        for item_id, resource_id in items:
            self._items[item_id] = _LeaseEntry(
                item_id=item_id,
                resource_id=resource_id,
                import_id=import_id,
                binding=binding,
                expires_at_unix=expires_at,
            )

    def release_import_items(
        self,
        *,
        binding: WebResourceBinding,
        import_id: str,
        item_ids: tuple[str, ...],
        preserve_binary: bool = False,
    ) -> int:
        """Revoke the underlying resources for the given items; return the count released.

        ``resource_loaded`` receipts use ``preserve_binary`` because a binary
        import only exposes lazy metadata until the page reads its bytes.
        A problem releasing one item (already gone, or the ledger no longer has
        it) never stops the rest of the batch from being processed.
        """

        assert_main_thread("ImportLeaseRegistry", "release_import_items")
        entries: list[tuple[str, _LeaseEntry]] = []
        for item_id in item_ids:
            entry = self._matching_entry(item_id, binding=binding, import_id=import_id)
            if entry is None:
                continue
            if preserve_binary and self._is_live_binary(entry):
                continue
            entries.append((item_id, entry))
        return self._release_entries(tuple(entries))

    def matching_import_item_count(
        self,
        *,
        binding: WebResourceBinding,
        import_id: str,
        item_ids: tuple[str, ...],
    ) -> int:
        """Return how many distinct item ids belong to this binding/import."""

        assert_main_thread("ImportLeaseRegistry", "matching_import_item_count")
        return sum(
            self._matching_entry(item_id, binding=binding, import_id=import_id) is not None
            for item_id in dict.fromkeys(item_ids)
        )

    def sweep_expired_leases(self, *, now: float | None = None) -> None:
        """Revoke every expired item as a cleanup backstop."""

        assert_main_thread("ImportLeaseRegistry", "sweep_expired_leases")
        current = self._resolve_now(now)
        self._release_entries(
            tuple((item_id, entry) for item_id, entry in self._items.items() if entry.expires_at_unix <= current)
        )

    def discard_import(self, *, binding: WebResourceBinding, import_id: str) -> int:
        """Revoke the resources of one undelivered batch."""

        assert_main_thread("ImportLeaseRegistry", "discard_import")
        return self._discard_where(lambda entry: entry.binding == binding and entry.import_id == import_id)

    def discard_session(self, *, session: WebSessionInfo) -> int:
        """Revoke and remove every lease item owned by one session."""

        assert_main_thread("ImportLeaseRegistry", "discard_session")
        return self._discard_where(
            lambda entry: (
                entry.binding.plugin_id == session.plugin_id
                and entry.binding.client_key == session.client_key
                and entry.binding.session_id == session.session_id
            )
        )

    def describe(self, *, item_id: str) -> ImportLeaseItem | None:
        """Return a public snapshot of one leased item, if it exists."""

        entry = self._items.get(item_id)
        if entry is None:
            return None
        return ImportLeaseItem(
            item_id=entry.item_id, resource_id=entry.resource_id, expires_at_unix=entry.expires_at_unix
        )

    def _matching_entry(self, item_id: str, *, binding: WebResourceBinding, import_id: str) -> _LeaseEntry | None:
        entry = self._items.get(item_id)
        if entry is None or entry.binding != binding or entry.import_id != import_id:
            return None
        return entry

    def _is_live_binary(self, entry: _LeaseEntry) -> bool:
        ref = self.ledger.current_ref(binding=entry.binding, resource_id=entry.resource_id)
        return ref is not None and ref.kind == "binary"

    def _discard_where(self, predicate: Callable[[_LeaseEntry], bool]) -> int:
        return self._release_entries(
            tuple((item_id, entry) for item_id, entry in self._items.items() if predicate(entry))
        )

    def _release_entries(self, entries: tuple[tuple[str, _LeaseEntry], ...]) -> int:
        released = 0
        errors: list[Exception] = []
        attempted_item_ids: set[str] = set()
        for item_id, entry in entries:
            if item_id in attempted_item_ids:
                continue
            attempted_item_ids.add(item_id)
            if self._items.get(item_id) is not entry:
                continue
            try:
                self.ledger.revoke_resource(binding=entry.binding, resource_id=entry.resource_id)
            except RECOVERABLE_EXCEPTIONS as exc:
                errors.append(exc)
                continue
            self._items.pop(item_id, None)
            released += 1
        if errors:
            for cleanup_error in errors[1:]:
                errors[0].add_note(f"Additional import lease cleanup failed: {cleanup_error}")
            raise errors[0]
        return released

    def _resolve_now(self, now: float | None) -> float:
        return self.clock() if now is None else now


def get_import_lease_registry() -> ImportLeaseRegistry:
    """Return the process-shared import lease registry."""

    raw = cast(
        object,
        get_or_create_owned_state(
            namespace=_RUNTIME_NAMESPACE,
            name=_IMPORT_LEASE_REGISTRY_NAME,
            state_kind="runtime.webui.resource_import_lease",
            state_abi=1,
            factory=ImportLeaseRegistry,
        ),
    )
    if isinstance(raw, ImportLeaseRegistry):
        return raw
    raise RuntimeError("Nexus Web import lease registry slot is invalid.")


__all__ = [
    "IMPORT_LEASE_TTL_SECONDS",
    "ImportLeaseItem",
    "ImportLeaseRegistry",
    "get_import_lease_registry",
]
