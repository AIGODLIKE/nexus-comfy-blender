"""Host-side external file import routing for Web windows.

Import policy, MIME handling, and resource publishing live in
``host/resource_io``; this module keeps only the drop-target resolution and the
event dispatch specific to passive (drag / paste) import gestures, delegating
the actual import preparation to the shared Resource IO core.

Zero-declaration: a window imports passive drag/paste gestures under the
framework default policy without declaring anything. Two optional specs
override that default -- the legacy ``external_files`` spec (an explicit
gesture allowlist), or the unified ``resource_io.imports`` spec (accept list
and limits only, no source gating). ``_gated_import_spec`` below is the single
place that resolves whichever applies into one normalized ``ImportPolicy``
plus the wire-facing ``source`` string, so every caller here (drop
hit-testing, drop dispatch, keyboard paste) stays agnostic to it.
"""

from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from ...contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ...contracts.json import JSONValue
from ...contracts.session import WebSessionInfo, WebSessionStatus
from ...contracts.window import WebExternalFilesSpec, WebResourceImportsSpec
from ...runtime.input.router import web_window_local_to_pointer_coordinates
from ...runtime.webui.event_dispatch import (
    WEBUI_EXTERNAL_FILES_IMPORT_EVENT,
    debug_event_subscription_count,
    emit_webui_event_to_session,
    event_subscription_count,
)
from ..draw_loop.event_pump import pump_web_host_events
from ..resource_io import (
    ImportPolicy,
    ResourceOperationBinding,
    get_import_buffer_registry,
    new_import_id,
    prepare_import_items,
)
from ..resource_io.import_ import discard_prepared_import
from ..window.registry import WebHostAreaKey, WebWindowRecord, WebWindowRegistry
from .pointer import WebHostPointerHit, hit_test_web_host_pointer

ExternalFileSource = Literal["drop", "paste"]

# resource_io's import-source vocabulary distinguishes "paste_files" paths
# from "paste_image" bitmap bytes. Path-based gestures use the mapping below;
# dispatch_clipboard_bitmap_paste publishes the bitmap source directly.
_RESOURCE_IO_SOURCE_FOR_GESTURE: dict[ExternalFileSource, str] = {
    "drop": "drop",
    "paste": "paste_files",
}

# Zero-declaration default: empty accept means "no type whitelist" (any file),
# the import policy a window gets when it declares no external_files /
# resource_io.imports spec at all.
_DEFAULT_IMPORTS_SPEC = WebResourceImportsSpec(accept=())


@dataclass(frozen=True, slots=True)
class ExternalFileDropTarget:
    """One Web window resolved as the target of an external file drop."""

    record: WebWindowRecord
    session: WebSessionInfo
    client_point: tuple[float, float]


@dataclass(frozen=True, slots=True)
class ExternalFileImportResult:
    """Summary of one external file import dispatch."""

    targeted: bool
    delivered: int = 0
    accepted_files: int = 0
    rejected_files: int = 0
    subscription_count: int = 0
    document_subscription_count: int = 0


@dataclass(frozen=True, slots=True)
class _GatedImportSpec:
    """One window's resolved import policy plus the wire-facing source string."""

    policy: ImportPolicy
    wire_source: str


def external_file_drop_target_at_area_point(
    *,
    area_key: WebHostAreaKey | None,
    x: float,
    y: float,
    registry: WebWindowRegistry | None = None,
) -> ExternalFileDropTarget | None:
    """Return the topmost Web window that accepts file drop at one Area point."""

    hit = hit_test_web_host_pointer(area_key=area_key, x=x, y=y, registry=registry)
    if (
        hit is None
        or not record_accepts_external_file_drop(hit.record)
        or hit.session.status != WebSessionStatus.RUNNING
        or hit.session.document_id is None
        or hit.record.session_id != hit.session.session_id
        or hit.record.surface_id != hit.session.surface_id
    ):
        return None
    return _target_from_hit(hit)


def record_accepts_external_file_drop(record: WebWindowRecord) -> bool:
    """Return whether ``record`` accepts a file drop.

    Zero-declaration: every Web window accepts drop under the framework default
    import policy; a legacy ``external_files`` spec still narrows a window to
    its own explicit gesture allowlist. A cheap membership check only -- it
    deliberately does not build an ``ImportPolicy`` (see ``_gated_import_spec``)
    so it stays safe to call on every tick of the native-drag ``poll_drop``
    hot path.
    """

    if record.external_files is not None:
        return "drop" in record.external_files.gestures
    return True


def dispatch_external_file_import(
    *,
    record: WebWindowRecord,
    session: WebSessionInfo,
    paths: tuple[Path | str, ...],
    source: ExternalFileSource,
    client_point: tuple[float, float] | None,
) -> ExternalFileImportResult:
    """Publish external files as document resources and notify (or buffer for) the page.

    Files are always published up front, regardless of subscription state --
    matching how the pick/import-directory wire path already always publishes
    -- and the ledger's own TTL/grooming is what bounds an unclaimed publish.
    When nobody is currently subscribed to the import event, the prepared
    payload is buffered (see ``resource_io.buffer``) instead of being emitted,
    so a subscription that arrives moments later can still receive it.
    """

    gated = _gated_import_spec(record, source=source)
    if gated is None or not paths or session.document_id is None:
        # No accepted gesture, no paths, or no active document to bind a
        # lease/buffer entry to; the wire pick/import-directory path never
        # reaches the last state either since it needs a live document.
        return ExternalFileImportResult(targeted=False)
    import_id = new_import_id()
    files, rejected = prepare_import_items(session=session, paths=paths, policy=gated.policy, import_id=import_id)
    return _deliver_import_payload(
        session=session,
        source=gated.wire_source,
        import_id=import_id,
        files=files,
        rejected=rejected,
        client_point=client_point,
    )


def _deliver_import_payload(
    *,
    session: WebSessionInfo,
    source: str,
    import_id: str,
    files: list[JSONValue],
    rejected: list[JSONValue],
    client_point: tuple[float, float] | None,
) -> ExternalFileImportResult:
    """Emit or buffer one prepared import payload for the page.

    Shared by path-based imports (drag / paste_files) and clipboard bitmap
    paste (paste_image): once items are published, delivery is identical --
    buffer when the document has no import subscriber yet, otherwise emit.
    """

    subscription_count = event_subscription_count(
        plugin_id=session.plugin_id,
        client_key=session.client_key,
        name=WEBUI_EXTERNAL_FILES_IMPORT_EVENT,
    )
    document_subscription_count = debug_event_subscription_count(session=session)
    payload: dict[str, JSONValue] = {
        "importId": import_id,
        "source": source,
        "clientPoint": None if client_point is None else {"x": client_point[0], "y": client_point[1]},
        "files": files,
        "rejected": rejected,
    }
    buffered = False
    try:
        delivered = emit_webui_event_to_session(
            session=session,
            name=WEBUI_EXTERNAL_FILES_IMPORT_EVENT,
            payload=payload,
        )
        if not delivered:
            buffered = (
                get_import_buffer_registry()
                .buffer_import(
                    binding=ResourceOperationBinding.from_session(session),
                    payload=payload,
                )
                .buffered
            )
    except RECOVERABLE_EXCEPTIONS:
        discard_prepared_import(session=session, import_id=import_id)
        raise
    if delivered:
        _pump_session(session)
    elif not buffered:
        discard_prepared_import(session=session, import_id=import_id)
    return ExternalFileImportResult(
        targeted=True,
        delivered=delivered,
        accepted_files=len(files),
        rejected_files=len(rejected),
        subscription_count=subscription_count,
        document_subscription_count=document_subscription_count,
    )


def flush_buffered_external_file_imports(*, session: WebSessionInfo) -> int:
    """Deliver any import batches buffered for this document before it subscribed.

    Safe to call on every ``event.subscribe`` for the import event, including
    ref-count bumps of an already-live subscription: ``flush_imports`` empties
    the buffer on the first call, so later calls are cheap no-ops.
    """

    if session.document_id is None:
        return 0
    binding = ResourceOperationBinding.from_session(session)
    delivered = 0
    for payload in get_import_buffer_registry().flush_imports(binding=binding):
        delivered += emit_webui_event_to_session(
            session=session,
            name=WEBUI_EXTERNAL_FILES_IMPORT_EVENT,
            payload=payload,
        )
    if delivered:
        _pump_session(session)
    return delivered


def record_accepts_bitmap_paste(record: WebWindowRecord) -> bool:
    """Whether a window opts into host takeover of clipboard bitmap paste.

    Opt-in via the explicit ``paste_image`` source only. Unlike drag or file
    paste, a raw bitmap paste (Ctrl+V) is otherwise left to the page: a canvas
    that already handles the browser paste event (e.g. tldraw) must keep getting
    Ctrl+V, so the host intercepts it only when the window asks to.
    """

    imports_spec = record.resource_io.imports if record.resource_io is not None else None
    return imports_spec is not None and "paste_image" in imports_spec.sources


def dispatch_clipboard_bitmap_paste(
    *,
    record: WebWindowRecord,
    session: WebSessionInfo,
    png_bytes: bytes,
) -> ExternalFileImportResult:
    """Publish a pasted clipboard bitmap (already normalized to PNG) as paste_image.

    The source is raw bytes with no filesystem path, so the bytes are staged to
    a temp PNG that the shared publish path reads and copies into the resource
    cache; ``paste_image`` is the wire source the page sees. Only windows that
    declare the ``paste_image`` source are taken over; otherwise this no-ops so
    Ctrl+V stays with the page (see ``record_accepts_bitmap_paste``).
    """

    imports_spec = record.resource_io.imports if record.resource_io is not None else None
    if (
        not png_bytes
        or session.document_id is None
        or imports_spec is None
        or "paste_image" not in imports_spec.sources
    ):
        return ExternalFileImportResult(targeted=False)
    policy = _import_policy(imports_spec)
    import_id = new_import_id()
    files, rejected = _prepare_bitmap_item(session=session, png_bytes=png_bytes, policy=policy, import_id=import_id)
    return _deliver_import_payload(
        session=session,
        source="paste_image",
        import_id=import_id,
        files=files,
        rejected=rejected,
        client_point=None,
    )


def _prepare_bitmap_item(
    *,
    session: WebSessionInfo,
    png_bytes: bytes,
    policy: ImportPolicy,
    import_id: str,
) -> tuple[list[JSONValue], list[JSONValue]]:
    staging_dir = Path(tempfile.mkdtemp(prefix="nexus_paste_bitmap_"))
    staging_path = staging_dir / "pasted-image.png"
    try:
        staging_path.write_bytes(png_bytes)
        return prepare_import_items(session=session, paths=(staging_path,), policy=policy, import_id=import_id)
    finally:
        _cleanup_bitmap_staging(staging_path, staging_dir)


def _cleanup_bitmap_staging(staging_path: Path, staging_dir: Path) -> None:
    # prepare_import_items copies accepted bytes into the resource cache, so the
    # staged file is disposable once it returns (or if publishing raised).
    try:
        staging_path.unlink(missing_ok=True)
        staging_dir.rmdir()
    except OSError as exc:
        ignore_exception(
            "WebHostExternalFiles",
            exc,
            "failed to clean up pasted bitmap staging file",
            throttle_key="WebHostExternalFiles:bitmap_staging_cleanup",
        )


def _gated_import_spec(record: WebWindowRecord, *, source: ExternalFileSource) -> _GatedImportSpec | None:
    if record.external_files is not None:
        spec = record.external_files
        if source not in spec.gestures:
            return None
        return _GatedImportSpec(policy=_import_policy(spec), wire_source=source)
    # Zero-declaration: no legacy external_files spec -> import under the
    # declared resource_io.imports policy, or the framework default when even
    # that is absent, never gating by the declared source list.
    resource_source = _RESOURCE_IO_SOURCE_FOR_GESTURE[source]
    imports_spec = record.resource_io.imports if record.resource_io is not None else None
    resolved = imports_spec if imports_spec is not None else _DEFAULT_IMPORTS_SPEC
    return _GatedImportSpec(policy=_import_policy(resolved), wire_source=resource_source)


def _import_policy(spec: WebExternalFilesSpec | WebResourceImportsSpec) -> ImportPolicy:
    return ImportPolicy(
        accept=frozenset(spec.accept) or None,
        max_files=spec.max_files,
        max_file_bytes=spec.max_file_bytes,
        max_batch_bytes=spec.max_batch_bytes,
    )


def _target_from_hit(hit: WebHostPointerHit) -> ExternalFileDropTarget:
    coordinates = web_window_local_to_pointer_coordinates(hit.session, hit.local_x, hit.local_y)
    return ExternalFileDropTarget(
        record=hit.record,
        session=hit.session,
        client_point=(coordinates.css.x, coordinates.css.y),
    )


def _pump_session(session: WebSessionInfo) -> None:
    try:
        pump_web_host_events(session_ids=(session.session_id,))
    except RuntimeError as exc:
        ignore_exception(
            "WebHostExternalFiles",
            exc,
            "failed to pump external file import event",
            throttle_key=f"WebHostExternalFiles:pump:{session.session_id}",
        )


__all__ = [
    "ExternalFileDropTarget",
    "ExternalFileImportResult",
    "ExternalFileSource",
    "dispatch_clipboard_bitmap_paste",
    "dispatch_external_file_import",
    "external_file_drop_target_at_area_point",
    "flush_buffered_external_file_imports",
    "record_accepts_bitmap_paste",
    "record_accepts_external_file_drop",
]
