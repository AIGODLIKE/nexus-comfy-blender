"""DestinationRef tickets: an operation-scoped handle onto a real save path.

A ticket exists so the page can hold an opaque ``destinationId`` while the
host alone keeps the real filesystem path. ``real_path`` must never be
serialized into any page-facing payload; ``destination_ticket_to_json``
below is the only sanctioned way to describe a ticket to the page, and it
deliberately omits ``real_path``.

DestinationRefs carry no wall-clock TTL: a user may sit in a native save
dialog indefinitely. They are invalidated only by
explicit action -- reload, session close, cancel, commit completion, or
operation cleanup -- all expressed here as ``discard_*`` calls driven by the
owning operation/session lifecycle.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, cast

from ...contracts.json import JSONValue
from ...contracts.session import WebSessionInfo
from ...contracts.thread_affinity import assert_main_thread
from ...identity.resolution import shared_namespace
from ...sharing import get_or_create_owned_state
from .operations import ResourceOperationBinding

_HOST_NAMESPACE = shared_namespace("host")
_TICKETS_REGISTRY_NAME = "resource_destination_tickets"

DestinationKind = Literal["file", "directory"]


@dataclass(frozen=True, slots=True)
class DestinationTicket:
    """One issued save destination, scoped to the operation that picked it."""

    destination_id: str
    binding: ResourceOperationBinding
    kind: DestinationKind
    real_path: Path
    operation_id: str


def _new_tickets() -> dict[str, DestinationTicket]:
    return {}


@dataclass(slots=True)
class DestinationTicketRegistry:
    """Process-shared registry of issued destination tickets."""

    _tickets: dict[str, DestinationTicket] = field(default_factory=_new_tickets)

    def issue_destination(
        self,
        *,
        binding: ResourceOperationBinding,
        kind: DestinationKind,
        real_path: Path,
        operation_id: str,
    ) -> str:
        """Issue one destination ticket and return its opaque id."""

        assert_main_thread("DestinationTicketRegistry", "issue_destination")
        destination_id = _new_destination_id()
        self._tickets[destination_id] = DestinationTicket(
            destination_id=destination_id,
            binding=binding,
            kind=kind,
            real_path=Path(real_path),
            operation_id=operation_id,
        )
        return destination_id

    def resolve_destination(
        self, *, destination_id: str, binding: ResourceOperationBinding
    ) -> DestinationTicket | None:
        """Return the ticket if it exists and belongs to ``binding``."""

        ticket = self._tickets.get(destination_id)
        if ticket is None or ticket.binding != binding:
            return None
        return ticket

    def take_destination(self, *, destination_id: str, binding: ResourceOperationBinding) -> DestinationTicket | None:
        """Transfer one matching ticket to a commit transaction."""

        assert_main_thread("DestinationTicketRegistry", "take_destination")
        ticket = self.resolve_destination(destination_id=destination_id, binding=binding)
        if ticket is None:
            return None
        self._tickets.pop(destination_id, None)
        return ticket

    def discard_by_operation(self, *, operation_id: str, binding: ResourceOperationBinding) -> int:
        """Invalidate unclaimed tickets matching the operation and its document binding."""

        assert_main_thread("DestinationTicketRegistry", "discard_by_operation")
        return self._discard_where(lambda ticket: ticket.operation_id == operation_id and ticket.binding == binding)

    def discard_session(self, *, session: WebSessionInfo) -> int:
        """Invalidate every ticket owned by one session; return the count."""

        assert_main_thread("DestinationTicketRegistry", "discard_session")
        return self._discard_where(
            lambda ticket: (
                ticket.binding.plugin_id == session.plugin_id
                and ticket.binding.client_key == session.client_key
                and ticket.binding.session_id == session.session_id
            )
        )

    def _discard_where(self, predicate: Callable[[DestinationTicket], bool]) -> int:
        removed = 0
        for destination_id, ticket in tuple(self._tickets.items()):
            if predicate(ticket):
                self._tickets.pop(destination_id, None)
                removed += 1
        return removed


def _new_destination_id() -> str:
    return f"dest_{secrets.token_hex(12)}"


def destination_ticket_to_json(ticket: DestinationTicket, *, existing_file: bool = False) -> dict[str, JSONValue]:
    """Return the page-safe summary of a ticket; ``real_path`` never appears here."""

    result: dict[str, JSONValue] = {"destinationId": ticket.destination_id, "kind": ticket.kind}
    if ticket.kind == "file" and existing_file:
        result["existingFileName"] = ticket.real_path.name
    return result


def get_destination_ticket_registry() -> DestinationTicketRegistry:
    """Return the process-shared destination ticket registry."""

    raw = cast(
        object,
        get_or_create_owned_state(
            namespace=_HOST_NAMESPACE,
            name=_TICKETS_REGISTRY_NAME,
            state_kind="host.resource_io.destination_tickets",
            state_abi=1,
            factory=DestinationTicketRegistry,
        ),
    )
    if isinstance(raw, DestinationTicketRegistry):
        return raw
    raise RuntimeError("Nexus Web destination ticket registry slot is invalid.")


__all__ = [
    "DestinationKind",
    "DestinationTicket",
    "DestinationTicketRegistry",
    "destination_ticket_to_json",
    "get_destination_ticket_registry",
]
