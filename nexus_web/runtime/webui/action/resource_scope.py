"""Action-scoped uploaded resource take support."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

from ....contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from ....public import WebTakenResource
from ..protocol_base import WebUIErrorCode, WebUIProtocolError
from ..resource.ledger import WebResourceLedger, get_web_resource_ledger
from ..resource.manifest import resource_key, unlink_if_present
from ..resource.types import WebResourceBinding, WebResourceUploadRecord


def _new_taken_paths() -> list[Path]:
    return []


@dataclass(slots=True)
class WebUIActionResourceScope:
    """Own temporary files taken during one action handler call."""

    plugin_id: str
    client_key: str
    session_id: str
    document_id: str
    surface_id: str | None
    browser_state_key: str
    connection_epoch: int
    window_key: str | None
    allow_take: bool = False
    ledger: WebResourceLedger = field(default_factory=get_web_resource_ledger)
    _taken_paths: list[Path] = field(default_factory=_new_taken_paths, init=False)
    _closed: bool = field(default=False, init=False)

    def take(self, resource_id: str) -> WebTakenResource:
        """Take one uploaded resource file for the active action handler."""

        if self._closed:
            raise WebUIProtocolError(WebUIErrorCode.SESSION_CLOSED, "Web action resource scope is closed.")
        if not self.allow_take:
            raise WebUIProtocolError(
                WebUIErrorCode.PERMISSION_DENIED,
                "Web action resource access requires resource.write permission.",
            )
        binding = self._binding()
        taken = take_uploaded_resource(ledger=self.ledger, binding=binding, resource_id=resource_id)
        linked_path = _link_taken_path_for_mime(taken.path, mime=taken.mime)
        self._taken_paths.append(taken.path)
        if linked_path == taken.path:
            return taken
        self._taken_paths.append(linked_path)
        return WebTakenResource(
            resource_id=taken.resource_id,
            path=linked_path,
            mime=taken.mime,
            byte_length=taken.byte_length,
        )

    def cleanup(self) -> None:
        """Delete files taken by this action scope."""

        self._closed = True
        for path in tuple(self._taken_paths):
            try:
                unlink_if_present(path)
            except RECOVERABLE_EXCEPTIONS as exc:
                ignore_exception(
                    "WebUIBridge",
                    exc,
                    "failed to delete taken Web resource file",
                    throttle_key="WebUIBridge:taken_resource_cleanup",
                )
        self._taken_paths.clear()

    def _binding(self) -> WebResourceBinding:
        if self.surface_id is None or not self.browser_state_key:
            raise WebUIProtocolError(WebUIErrorCode.RESOURCE_NOT_AVAILABLE, "Web uploaded resource is not available.")
        return WebResourceBinding(
            plugin_id=self.plugin_id,
            client_key=self.client_key,
            window_key=self.window_key,
            session_id=self.session_id,
            document_id=self.document_id,
            surface_id=self.surface_id,
            browser_state_key=self.browser_state_key,
            connection_epoch=self.connection_epoch,
        )


def take_uploaded_resource(
    *,
    ledger: WebResourceLedger,
    binding: WebResourceBinding,
    resource_id: str,
) -> WebTakenResource:
    """Validate and consume one helper-uploaded resource file."""

    normalized_resource_id = _normalize_resource_id(resource_id)
    resource_key_value = resource_key(binding=binding, resource_id=normalized_resource_id)
    record = ledger._stored_record(resource_key_value)
    if not isinstance(record, WebResourceUploadRecord) or record.binding != binding:
        raise WebUIProtocolError(WebUIErrorCode.RESOURCE_NOT_AVAILABLE, "Web uploaded resource is not available.")
    if record.expires_at_unix <= ledger._clock():
        _discard_unavailable_upload(ledger, record)
        raise WebUIProtocolError(WebUIErrorCode.RESOURCE_NOT_AVAILABLE, "Web uploaded resource is not available.")
    manifest_path = ledger.manifest_dir / record.manifest_filename
    data_path = ledger.data_dir / record.data_filename
    if manifest_path.exists():
        raise WebUIProtocolError(WebUIErrorCode.RESOURCE_NOT_AVAILABLE, "Web uploaded resource is not ready.")
    try:
        byte_length = data_path.stat().st_size
    except OSError as exc:
        _discard_unavailable_upload(ledger, record)
        raise WebUIProtocolError(
            WebUIErrorCode.RESOURCE_NOT_AVAILABLE, "Web uploaded resource is not available."
        ) from exc
    if not data_path.is_file() or byte_length != record.byte_length:
        _discard_unavailable_upload(ledger, record)
        raise WebUIProtocolError(WebUIErrorCode.RESOURCE_NOT_AVAILABLE, "Web uploaded resource is not available.")
    ledger._pop_stored_record(resource_key_value)
    return WebTakenResource(
        resource_id=record.resource_id,
        path=data_path,
        mime=record.mime,
        byte_length=record.byte_length,
    )


def _normalize_resource_id(value: str) -> str:
    resource_id = str(value).strip()
    if not resource_id or "\0" in resource_id:
        raise WebUIProtocolError(WebUIErrorCode.INVALID_PARAMS, "Web uploaded resource id is invalid.")
    return resource_id


def _link_taken_path_for_mime(path: Path, *, mime: str) -> Path:
    suffix = _path_suffix_for_mime(mime)
    if not suffix or path.suffix.lower() == suffix:
        return path
    for _ in range(8):
        linked_path = path.with_name(f"{path.stem}.{secrets.token_hex(8)}{suffix}")
        try:
            os.link(path, linked_path)
            return linked_path
        except FileExistsError:
            continue
        except OSError:
            return path
    return path


def _path_suffix_for_mime(mime: str) -> str:
    normalized = mime.lower().split(";", 1)[0].strip()
    if normalized == "image/png":
        return ".png"
    if normalized == "image/jpeg":
        return ".jpg"
    if normalized == "image/webp":
        return ".webp"
    return ""


def _discard_unavailable_upload(ledger: WebResourceLedger, record: WebResourceUploadRecord) -> None:
    try:
        ledger._delete_upload_record_files(record)
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "WebUIBridge",
            exc,
            "failed to delete unavailable Web upload files",
            throttle_key="WebUIBridge:upload_resource_cleanup",
        )
        return
    ledger._pop_stored_record(record.resource_key)


__all__ = ["WebUIActionResourceScope", "take_uploaded_resource"]
