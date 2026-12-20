"""Publish a validated local file as a one-shot document resource.

Extracted from the original ``host/input/external_files.py`` publish path so every
import source (drag, paste, pick, directory) shares one validation and
registration route. Byte length is re-checked against the pre-scan value,
images are pixel-bounded, and the resource is registered with the default
data TTL. The caller supplies the already leased item and resource IDs.
"""

from __future__ import annotations

from pathlib import Path

from ...contracts.errors import WebSessionError, WebSessionErrorCode
from ...contracts.json import JSONValue
from ...runtime.webui.resource.file import (
    copy_validated_resource_file_writer,
    describe_resource_file,
)
from ...runtime.webui.resource.image_file import (
    copy_validated_image_file_writer,
    describe_image_file,
    image_ref_extra,
)
from ...runtime.webui.resource.issue import WebResourceDataWriter
from ...runtime.webui.resource.ledger import get_web_resource_ledger
from ...runtime.webui.resource.protocol import WebUIResourceRef, resource_ref_to_json
from ...runtime.webui.resource.types import DEFAULT_RESOURCE_TTL_SECONDS, WebResourceBinding
from .errors import ResourceIORejectionCode
from .mime import DEFAULT_BYTES_MIME, MAX_IMAGE_PIXELS, SVG_MIME


def publish_local_file(
    *,
    binding: WebResourceBinding,
    item_id: str,
    resource_id: str,
    path: Path,
    name: str,
    mime: str,
    expected_byte_length: int,
) -> JSONValue:
    """Validate and register one local file, returning its wire file item."""

    if mime == SVG_MIME:
        svg_descriptor = describe_resource_file(path=path)
        _require_unchanged_byte_length(svg_descriptor.byte_length, expected=expected_byte_length)
        ref = _register_resource(
            binding=binding,
            resource_id=resource_id,
            kind="binary",
            mime=mime,
            byte_length=svg_descriptor.byte_length,
            writer=copy_validated_resource_file_writer(svg_descriptor),
            extra=None,
        )
        return _published_item(item_id=item_id, name=name, mime=mime, ref=ref, width=None, height=None)
    if mime.startswith("image/"):
        image_descriptor = describe_image_file(path=path, mime=mime)
        _require_unchanged_byte_length(image_descriptor.byte_length, expected=expected_byte_length)
        if image_descriptor.width * image_descriptor.height > MAX_IMAGE_PIXELS:
            raise WebSessionError(WebSessionErrorCode.RESOURCE_BUDGET_EXCEEDED, "Web resource image is too large.")
        ref = _register_resource(
            binding=binding,
            resource_id=resource_id,
            kind="image",
            mime=image_descriptor.mime,
            byte_length=image_descriptor.byte_length,
            writer=copy_validated_image_file_writer(image_descriptor),
            extra=image_ref_extra(descriptor=image_descriptor),
        )
        return _published_item(
            item_id=item_id,
            name=name,
            mime=image_descriptor.mime,
            ref=ref,
            width=image_descriptor.width,
            height=image_descriptor.height,
        )
    file_descriptor = describe_resource_file(path=path)
    _require_unchanged_byte_length(file_descriptor.byte_length, expected=expected_byte_length)
    ref = _register_resource(
        binding=binding,
        resource_id=resource_id,
        kind="text" if mime in {"text/plain", "application/json"} else "binary",
        mime=mime,
        byte_length=file_descriptor.byte_length,
        writer=copy_validated_resource_file_writer(file_descriptor, allow_image_bytes=mime == DEFAULT_BYTES_MIME),
        extra=None,
    )
    return _published_item(item_id=item_id, name=name, mime=mime, ref=ref, width=None, height=None)


def rejection_code_for_publish_error(exc: WebSessionError) -> ResourceIORejectionCode:
    """Map a publish-time session error to a stable import rejection code."""

    if exc.code == WebSessionErrorCode.RESOURCE_BUDGET_EXCEEDED:
        return ResourceIORejectionCode.RESOURCE_BUDGET_EXCEEDED
    if exc.code in {WebSessionErrorCode.LOCAL_RESOURCE_MISSING, WebSessionErrorCode.LOCAL_RESOURCE_NOT_FILE}:
        return ResourceIORejectionCode.UNREADABLE
    return ResourceIORejectionCode.INVALID_FILE


def _register_resource(
    *,
    binding: WebResourceBinding,
    resource_id: str,
    kind: str,
    mime: str,
    byte_length: int,
    writer: WebResourceDataWriter,
    extra: dict[str, JSONValue] | None,
) -> WebUIResourceRef:
    issue = get_web_resource_ledger().register_data_file(
        binding=binding,
        resource_id=resource_id,
        kind=kind,
        mime=mime,
        byte_length=byte_length,
        writer=writer,
        ttl_seconds=DEFAULT_RESOURCE_TTL_SECONDS,
        extra=extra,
    )
    return issue.ref


def _require_unchanged_byte_length(actual: int, *, expected: int) -> None:
    if actual != expected:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "External file changed while being imported.",
        )


def _published_item(
    *,
    item_id: str,
    name: str,
    mime: str,
    ref: WebUIResourceRef,
    width: int | None,
    height: int | None,
) -> JSONValue:
    return {
        "itemId": item_id,
        "name": name,
        "mime": mime,
        "byteLength": ref.byte_length,
        "width": width,
        "height": height,
        "resourceRef": resource_ref_to_json(ref),
    }


__all__ = [
    "publish_local_file",
    "rejection_code_for_publish_error",
]
