"""WebUI protocol helpers for the eight Resource IO async wire methods.

Split out of ``protocol.py`` (which stays scoped to the small envelope types
plus the ledger-backed resource.info/upload/url trio) purely to keep that
file under the maintainability file-length budget -- mirrors how
``animation_protocol.py`` and ``protocol.py`` already carry their
own method sets and parsers. ``WebUIResourceIOEnvelope`` is a structural
stand-in for ``protocol.WebUIRequest`` (same shape ``parse_action_request``
et al. consume) so this module never has to import back from ``protocol.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, get_args

from ....contracts.window import WebResourceOverwritePolicy
from ...web_limits import WEBUI_RESOURCE_COMMIT_MAX_ITEMS
from ..protocol_base import JSONValue, WebUIErrorCode, WebUIProtocolError, require_string_field

# The eight Resource IO async wire methods (pick/save/commit/cancel/report).
# Kept separate from protocol.WEBUI_RESOURCE_METHODS because they parse into a
# distinct request type (WebUIResourceIORequest) and route through the
# host-injected ResourceIOWireHandler rather than the ledger-backed resource
# dispatch.
WEBUI_RESOURCE_IO_METHODS: frozenset[str] = frozenset(
    {
        "resource.pickFiles",
        "resource.importDirectory",
        "resource.pickSaveTarget",
        "resource.pickSaveDirectory",
        "resource.commitSaveResource",
        "resource.commitSaveResources",
        "resource.cancelOperation",
        "resource.reportImport",
    }
)
# Mirrors host.resource_io.errors.ResourceReceiptKind's values. Kept as its own
# wire-level constant (not imported from host) because runtime.webui must not
# import host (importlinter contract 15); the wire protocol owns this string
# vocabulary independently of how host happens to model it internally.
_IMPORT_RECEIPT_KINDS: frozenset[str] = frozenset({"resource_loaded", "failed", "released"})
_SAVE_CONFLICT_POLICIES: frozenset[str] = frozenset(get_args(WebResourceOverwritePolicy))
_MAX_IMPORT_RECORDS = 128
_MAX_ITEM_IDS_PER_RECORD = 256


class WebUIResourceIOEnvelope(Protocol):
    @property
    def request_id(self) -> str: ...

    @property
    def session_id(self) -> str: ...

    @property
    def document_id(self) -> str: ...

    @property
    def channel(self) -> str: ...

    @property
    def method(self) -> str: ...


@dataclass(frozen=True, slots=True)
class WebUISaveCommitItem:
    """One page-requested pairing of a destination ticket and an uploaded resource."""

    destination_id: str
    resource_id: str
    suggested_name: str | None
    on_conflict: str


@dataclass(frozen=True, slots=True)
class WebUIImportReceiptRecord:
    """One page-reported functional outcome for a previously delivered import batch."""

    import_id: str
    trace_id: str
    receipt: str
    item_ids: tuple[str, ...]
    ok: bool
    message: str | None
    error: str | None


@dataclass(frozen=True, slots=True)
class WebUIResourceIORequest:
    """Validated request for one of the eight Resource IO async wire methods.

    Deliberately a separate type from protocol.WebUIResourceRequest (which
    stays scoped to the ledger-backed resource.info/upload/url trio): these
    eight methods carry option objects, item batches, and receipt batches
    that do not fit that type's narrow scalar fields.
    """

    request_id: str
    session_id: str
    document_id: str
    method: str
    filter_glob: str = ""
    initial_path: str | None = None
    multiple: bool = True
    suggested_name: str | None = None
    operation_id: str | None = None
    commit_items: tuple[WebUISaveCommitItem, ...] = ()
    import_records: tuple[WebUIImportReceiptRecord, ...] = ()


def parse_resource_io_request(value: JSONValue, request: WebUIResourceIOEnvelope) -> WebUIResourceIORequest:
    """Validate a decoded Resource IO wire request (one of the eight async methods)."""

    if request.channel != "resource" or request.method not in WEBUI_RESOURCE_IO_METHODS:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "Unsupported WebUI resource method.")
    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI request must be an object.")
    method = request.method
    # Deliberately a flat sequence of guard-and-return statements (never
    # elif): an elif chain nests each branch inside the previous If node's
    # orelse in the AST, which blows past the maintainability nesting-depth
    # ratchet for a 7-way branch. Independent top-level `if`s stay siblings.
    if method == "resource.pickFiles":
        return _pick_files_request(request, value)
    if method == "resource.importDirectory":
        return _import_directory_request(request, value)
    if method == "resource.pickSaveTarget":
        return _pick_save_target_request(request, value)
    if method == "resource.pickSaveDirectory":
        return _pick_save_directory_request(request, value)
    if method == "resource.commitSaveResource":
        return _base_request(request, commit_items=(_parse_commit_item(value),))
    if method == "resource.commitSaveResources":
        return _base_request(request, commit_items=_parse_commit_items(value))
    if method == "resource.cancelOperation":
        return _base_request(request, operation_id=require_string_field(value, "operationId"))
    return _base_request(request, import_records=_parse_import_records(value))


def _base_request(
    request: WebUIResourceIOEnvelope,
    *,
    filter_glob: str = "",
    initial_path: str | None = None,
    multiple: bool = True,
    suggested_name: str | None = None,
    operation_id: str | None = None,
    commit_items: tuple[WebUISaveCommitItem, ...] = (),
    import_records: tuple[WebUIImportReceiptRecord, ...] = (),
) -> WebUIResourceIORequest:
    return WebUIResourceIORequest(
        request_id=request.request_id,
        session_id=request.session_id,
        document_id=request.document_id,
        method=request.method,
        filter_glob=filter_glob,
        initial_path=initial_path,
        multiple=multiple,
        suggested_name=suggested_name,
        operation_id=operation_id,
        commit_items=commit_items,
        import_records=import_records,
    )


def _pick_files_request(request: WebUIResourceIOEnvelope, value: dict[str, JSONValue]) -> WebUIResourceIORequest:
    return _base_request(
        request,
        filter_glob=_optional_string(value, "filterGlob") or "",
        initial_path=_optional_string(value, "initialPath"),
        multiple=_optional_bool(value, "multiple", default=True),
    )


def _import_directory_request(request: WebUIResourceIOEnvelope, value: dict[str, JSONValue]) -> WebUIResourceIORequest:
    return _base_request(request, initial_path=_optional_string(value, "initialPath"))


def _pick_save_target_request(request: WebUIResourceIOEnvelope, value: dict[str, JSONValue]) -> WebUIResourceIORequest:
    return _base_request(
        request,
        filter_glob=_optional_string(value, "filterGlob") or "",
        initial_path=_optional_string(value, "initialPath"),
        suggested_name=_optional_string(value, "suggestedName"),
    )


def _pick_save_directory_request(
    request: WebUIResourceIOEnvelope, value: dict[str, JSONValue]
) -> WebUIResourceIORequest:
    return _base_request(request, initial_path=_optional_string(value, "initialPath"))


def _optional_string(value: dict[str, JSONValue], key: str) -> str | None:
    candidate = value.get(key)
    if candidate is None:
        return None
    if not isinstance(candidate, str) or not candidate:
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_PARAMS, f"WebUI request field {key!r} must be a non-empty string."
        )
    return candidate


def _optional_bool(value: dict[str, JSONValue], key: str, *, default: bool) -> bool:
    if key not in value:
        return default
    candidate = value[key]
    if not isinstance(candidate, bool):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, f"WebUI request field {key!r} must be a boolean.")
    return candidate


def _parse_conflict_policy(value: dict[str, JSONValue]) -> str:
    candidate = value.get("onConflict")
    if candidate is None:
        return "confirm"
    if not isinstance(candidate, str) or candidate not in _SAVE_CONFLICT_POLICIES:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI onConflict is invalid.")
    return candidate


def _parse_commit_item(value: dict[str, JSONValue]) -> WebUISaveCommitItem:
    return WebUISaveCommitItem(
        destination_id=require_string_field(value, "destinationId"),
        resource_id=require_string_field(value, "resourceId"),
        suggested_name=_optional_string(value, "suggestedName"),
        on_conflict=_parse_conflict_policy(value),
    )


def _parse_commit_items(value: dict[str, JSONValue]) -> tuple[WebUISaveCommitItem, ...]:
    raw_items = value.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_MESSAGE, "WebUI commitSaveResources requires a non-empty items array."
        )
    if len(raw_items) > WEBUI_RESOURCE_COMMIT_MAX_ITEMS:
        raise WebUIProtocolError(
            WebUIErrorCode.PAYLOAD_TOO_LARGE, "WebUI commitSaveResources items array is too large."
        )
    items: list[WebUISaveCommitItem] = []
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            raise WebUIProtocolError(
                WebUIErrorCode.INVALID_MESSAGE, "WebUI commitSaveResources item must be an object."
            )
        items.append(_parse_commit_item(raw_item))
    return tuple(items)


def _parse_item_ids(value: dict[str, JSONValue]) -> tuple[str, ...]:
    raw_ids = value.get("itemIds")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_MESSAGE, "WebUI reportImport record requires a non-empty itemIds array."
        )
    if len(raw_ids) > _MAX_ITEM_IDS_PER_RECORD:
        raise WebUIProtocolError(WebUIErrorCode.PAYLOAD_TOO_LARGE, "WebUI reportImport itemIds array is too large.")
    item_ids: list[str] = []
    seen_item_ids: set[str] = set()
    for raw_id in raw_ids:
        if not isinstance(raw_id, str) or not raw_id:
            raise WebUIProtocolError(
                WebUIErrorCode.INVALID_MESSAGE, "WebUI reportImport itemIds values must be non-empty strings."
            )
        if raw_id in seen_item_ids:
            continue
        seen_item_ids.add(raw_id)
        item_ids.append(raw_id)
    return tuple(item_ids)


def _parse_receipt_record(value: JSONValue) -> WebUIImportReceiptRecord:
    if not isinstance(value, dict):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI reportImport record must be an object.")
    receipt = require_string_field(value, "receipt")
    if receipt not in _IMPORT_RECEIPT_KINDS:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "WebUI reportImport receipt is invalid.")
    ok_value = value.get("ok")
    if not isinstance(ok_value, bool):
        raise WebUIProtocolError(WebUIErrorCode.INVALID_MESSAGE, "WebUI reportImport record 'ok' must be a boolean.")
    return WebUIImportReceiptRecord(
        import_id=require_string_field(value, "importId"),
        trace_id=require_string_field(value, "traceId"),
        receipt=receipt,
        item_ids=_parse_item_ids(value),
        ok=ok_value,
        message=_optional_string(value, "message"),
        error=_optional_string(value, "error"),
    )


def _parse_import_records(value: dict[str, JSONValue]) -> tuple[WebUIImportReceiptRecord, ...]:
    raw_records = value.get("records")
    if not isinstance(raw_records, list) or not raw_records:
        raise WebUIProtocolError(
            WebUIErrorCode.INVALID_MESSAGE, "WebUI reportImport requires a non-empty records array."
        )
    if len(raw_records) > _MAX_IMPORT_RECORDS:
        raise WebUIProtocolError(WebUIErrorCode.PAYLOAD_TOO_LARGE, "WebUI reportImport records array is too large.")
    return tuple(_parse_receipt_record(raw_record) for raw_record in raw_records)


__all__ = [
    "WEBUI_RESOURCE_IO_METHODS",
    "WebUIImportReceiptRecord",
    "WebUIResourceIOEnvelope",
    "WebUIResourceIORequest",
    "WebUISaveCommitItem",
    "parse_resource_io_request",
]
