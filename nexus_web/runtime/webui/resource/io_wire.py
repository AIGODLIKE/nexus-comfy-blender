"""Resource IO wire handler injection seam.

Mirrors ``interaction/transform_backend.py``'s single-slot backend port: a
process-shared registry holding one host-injected handler object, plus
register/discard/get accessors. Host owns the concrete implementation
(``host/resource_io/wire.py``); runtime.webui only defines the abstract
handler shape (a Protocol) and the shared slot, so it never imports host or
backend (importlinter contract 15). Host importing runtime.webui is allowed.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, cast, runtime_checkable

from ....contracts.json import JSONValue
from ....contracts.session import WebSessionInfo
from ....identity.resolution import shared_namespace
from ....sharing import get_or_create_owned_state
from ..protocol import WebUIResourceIORequest
from ..protocol_base import WebUIErrorCode

_NAMESPACE = shared_namespace("webui")
_HANDLER_SLOT_NAME = "resource_io_wire_handler"


@dataclass(frozen=True, slots=True)
class WebUIResourceIOOutcome:
    """Result of one Resource IO wire handler call: page-safe JSON or a wire error.

    Exactly one of (``result``) or (``error_code``, ``error_message``) is
    meaningful: dispatch reads ``error_code`` first and only falls back to
    ``result`` when it is ``None``.
    """

    result: JSONValue
    error_code: WebUIErrorCode | None
    error_message: str | None


def resource_io_success(result: JSONValue) -> WebUIResourceIOOutcome:
    """Build a successful Resource IO wire outcome."""

    return WebUIResourceIOOutcome(result=result, error_code=None, error_message=None)


def resource_io_error(code: WebUIErrorCode, message: str) -> WebUIResourceIOOutcome:
    """Build a failed Resource IO wire outcome."""

    return WebUIResourceIOOutcome(result=None, error_code=code, error_message=message)


@runtime_checkable
class ResourceIOWireHandler(Protocol):
    """Host-injected implementation of the eight Resource IO wire methods.

    Every method takes the requesting session plus the parsed wire request and
    returns an immediate, non-blocking outcome (an operation id, a synchronous
    ack, or a wire error) -- see the commit-3 spec's wire method table. Final
    results for the async pick/save/commit methods arrive later through the
    ``nexus.resource.completed`` framework event, not through these return
    values.
    """

    def pick_files(self, *, session: WebSessionInfo, request: WebUIResourceIORequest) -> WebUIResourceIOOutcome: ...

    def import_directory(
        self, *, session: WebSessionInfo, request: WebUIResourceIORequest
    ) -> WebUIResourceIOOutcome: ...

    def pick_save_target(
        self, *, session: WebSessionInfo, request: WebUIResourceIORequest
    ) -> WebUIResourceIOOutcome: ...

    def pick_save_directory(
        self, *, session: WebSessionInfo, request: WebUIResourceIORequest
    ) -> WebUIResourceIOOutcome: ...

    def commit_save_resource(
        self, *, session: WebSessionInfo, request: WebUIResourceIORequest
    ) -> WebUIResourceIOOutcome: ...

    def commit_save_resources(
        self, *, session: WebSessionInfo, request: WebUIResourceIORequest
    ) -> WebUIResourceIOOutcome: ...

    def cancel_operation(
        self, *, session: WebSessionInfo, request: WebUIResourceIORequest
    ) -> WebUIResourceIOOutcome: ...

    def report_import(self, *, session: WebSessionInfo, request: WebUIResourceIORequest) -> WebUIResourceIOOutcome: ...


def register_resource_io_wire_handler(handler: ResourceIOWireHandler) -> None:
    """Install the host-owned Resource IO wire handler, replacing any prior one."""

    _store()["handler"] = handler


def discard_resource_io_wire_handler() -> None:
    """Remove the host-owned Resource IO wire handler, if installed."""

    _store().pop("handler", None)


def get_resource_io_wire_handler() -> ResourceIOWireHandler | None:
    """Return the installed Resource IO wire handler, or ``None`` when unavailable."""

    handler = _store().get("handler")
    if isinstance(handler, ResourceIOWireHandler):
        return handler
    return None


def _new_handler_store() -> object:
    return {}


def _store() -> dict[str, object]:
    raw = get_or_create_owned_state(
        namespace=_NAMESPACE,
        name=_HANDLER_SLOT_NAME,
        state_kind="runtime.webui.resource_io_wire",
        state_abi=1,
        factory=_new_handler_store,
    )
    if isinstance(raw, dict):
        return cast(dict[str, object], raw)
    raise RuntimeError("WebUI resource IO wire handler shared slot is not a dictionary.")


__all__ = [
    "ResourceIOWireHandler",
    "WebUIResourceIOOutcome",
    "discard_resource_io_wire_handler",
    "get_resource_io_wire_handler",
    "register_resource_io_wire_handler",
    "resource_io_error",
    "resource_io_success",
]
