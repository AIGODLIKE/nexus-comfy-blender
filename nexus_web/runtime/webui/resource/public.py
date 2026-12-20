"""Public bridge resource facade adapters."""

from __future__ import annotations

import math
import os
import tempfile
from collections.abc import MutableSequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, cast

from ....contracts.client_context import WebClientContextLike, normalize_token, require_web_client_context
from ....contracts.errors import WebSessionError, WebSessionErrorCode
from ....contracts.json import JSONValue
from ....contracts.session import WebSessionInfo
from ....public import (
    WebResourceFileKind,
    WebResourceImageFormat,
    WebResourceImagePixels,
    WebResourceImageSource,
    WebResourceMeshObjectSource,
    WebResourceMeshSource,
    WebResourceRef,
)
from ..state.provider_context import current_state_provider_context
from .file import (
    copy_validated_resource_file_writer,
    describe_resource_file,
    normalize_file_resource_kind,
    normalize_file_resource_mime,
    require_non_image_resource,
    resource_payload_bytes,
)
from .float32 import (
    Float32ForeachPlan,
    Float32ResourcePolicy,
    Float32ResourceTarget,
    register_float32_foreach_resource,
)
from .image_file import (
    PNG_MIME,
    ImageFileDescriptor,
    copy_validated_image_file_writer,
    describe_image_file,
    mime_allows_png_export,
    normalize_mime,
    validate_image_payload_mime,
)
from .image_source import (
    blender_image_original_path,
    export_blender_image_png,
    image_color_space,
    image_source_ref_extra,
)
from .ledger import binding_from_session, get_web_resource_ledger
from .mesh import DEFAULT_MESH_MAX_TRIANGLES, register_mesh_resource
from .protocol import WebUIResourceRef, resource_ref_to_json
from .types import DEFAULT_RESOURCE_TTL_SECONDS, WebResourceBinding

_ImageFormat = Literal["bytes", "rgba32f"]
_RGBA_CHANNELS = 4
_RGBA32F_MIME = "application/octet-stream"


@dataclass(frozen=True, slots=True)
class _ImageShape:
    width: int
    height: int
    channels: int
    value_count: int


@dataclass(frozen=True, slots=True)
class _ImagePixelsForeachSource:
    pixels: WebResourceImagePixels

    def foreach_get(self, attribute: str, target: object) -> None:
        del attribute
        self.pixels.foreach_get(cast(MutableSequence[float], target))


def register_public_image_resource(
    *,
    client_context: object,
    key: str,
    mime: str,
    data: bytes | bytearray | memoryview | None,
    path: Path | str | None,
    image: WebResourceImageSource | None,
    source: WebResourceImageSource | None,
    format: WebResourceImageFormat,
    window_key: str | None,
    ttl_seconds: float | None,
) -> WebResourceRef:
    """Register one public image resource and return its page-visible ref."""

    image_format = _normalize_format(format)
    binding = _binding_for_resource(client_context=client_context, window_key=window_key)
    ttl = _normalize_ttl(ttl_seconds)
    if image_format == "bytes":
        return _register_bytes_image(
            binding=binding,
            key=key,
            mime=mime,
            data=data,
            path=path,
            image=image,
            source=source,
            ttl_seconds=ttl,
        )
    return _register_rgba32f_image(
        binding=binding,
        key=key,
        mime=mime,
        data=data,
        path=path,
        image=image,
        source=source,
        ttl_seconds=ttl,
    )


def register_public_file_resource(
    *,
    client_context: object,
    key: str,
    path: Path | str,
    mime: str,
    kind: WebResourceFileKind,
    window_key: str | None,
    ttl_seconds: float | None,
) -> WebResourceRef:
    binding = _binding_for_resource(client_context=client_context, window_key=window_key)
    ttl = _normalize_ttl(ttl_seconds)
    normalized_mime = normalize_file_resource_mime(mime)
    normalized_kind = normalize_file_resource_kind(kind)
    descriptor = describe_resource_file(path=path)
    require_non_image_resource(path=descriptor.path, mime=normalized_mime, header=descriptor.header)
    issue = get_web_resource_ledger().register_data_file(
        binding=binding,
        resource_id=_normalize_resource_key(key),
        kind=normalized_kind,
        mime=normalized_mime,
        byte_length=descriptor.byte_length,
        writer=copy_validated_resource_file_writer(descriptor),
        ttl_seconds=ttl,
    )
    return _public_ref(issue.ref)


def register_public_bytes_resource(
    *,
    client_context: object,
    key: str,
    data: bytes | bytearray | memoryview,
    mime: str,
    kind: WebResourceFileKind,
    window_key: str | None,
    ttl_seconds: float | None,
) -> WebResourceRef:
    binding = _binding_for_resource(client_context=client_context, window_key=window_key)
    ttl = _normalize_ttl(ttl_seconds)
    normalized_mime = normalize_file_resource_mime(mime)
    normalized_kind = normalize_file_resource_kind(kind)
    payload = resource_payload_bytes(data)
    require_non_image_resource(path=None, mime=normalized_mime, header=payload[:64])
    issue = get_web_resource_ledger().register_bytes(
        binding=binding,
        resource_id=_normalize_resource_key(key),
        kind=normalized_kind,
        mime=normalized_mime,
        data=payload,
        ttl_seconds=ttl,
    )
    return _public_ref(issue.ref)


def register_public_mesh_resource(
    *,
    client_context: object,
    key: str,
    object: WebResourceMeshObjectSource | None,
    mesh: WebResourceMeshSource | None,
    depsgraph: object | None,
    object_matrix: object | None,
    max_triangles: int = DEFAULT_MESH_MAX_TRIANGLES,
    window_key: str | None,
    ttl_seconds: float | None,
) -> WebResourceRef:
    binding = _binding_for_resource(client_context=client_context, window_key=window_key)
    ttl = _normalize_ttl(ttl_seconds)
    issue = register_mesh_resource(
        ledger=get_web_resource_ledger(),
        binding=binding,
        resource_id=_normalize_resource_key(key),
        mesh_object=object,
        mesh=mesh,
        depsgraph=depsgraph,
        object_matrix=object_matrix,
        max_triangles=max_triangles,
        ttl_seconds=ttl,
    )
    return _public_ref(issue.ref)


def public_resource_ref(*, client_context: object, key: str, window_key: str | None) -> WebResourceRef:
    """Return the current public resourceRef for one key."""

    context = require_web_client_context(client_context)
    binding = binding_from_session(_session_for_resource(context, window_key=window_key))
    ref = get_web_resource_ledger().current_ref(binding=binding, resource_id=_normalize_resource_key(key))
    if ref is None:
        raise WebSessionError(WebSessionErrorCode.LOCAL_RESOURCE_MISSING, "Web resource is not registered.")
    return _public_ref(ref)


def _register_bytes_image(
    *,
    binding: WebResourceBinding,
    key: str,
    mime: str,
    data: bytes | bytearray | memoryview | None,
    path: Path | str | None,
    image: WebResourceImageSource | None,
    source: WebResourceImageSource | None,
    ttl_seconds: float,
) -> WebResourceRef:
    _require_one_image_source(data=data, path=path, image=image, source=source)
    if source is not None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web resource byte image must use data, path, or image.",
        )
    if path is not None:
        descriptor = describe_image_file(path=path, mime=mime)
        return _register_image_file(binding=binding, key=key, descriptor=descriptor, ttl_seconds=ttl_seconds)
    if image is not None:
        return _register_blender_image_bytes(
            binding=binding,
            key=key,
            mime=mime,
            image=image,
            ttl_seconds=ttl_seconds,
        )
    if data is None:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource image data is required.")
    payload = bytes(data)
    normalized_mime = validate_image_payload_mime(payload=payload, mime=mime)
    issue = get_web_resource_ledger().register_bytes(
        binding=binding,
        resource_id=_normalize_resource_key(key),
        kind="image",
        mime=normalized_mime,
        data=payload,
        ttl_seconds=ttl_seconds,
    )
    return _public_ref(issue.ref)


def _register_rgba32f_image(
    *,
    binding: WebResourceBinding,
    key: str,
    mime: str,
    data: bytes | bytearray | memoryview | None,
    path: Path | str | None,
    image: WebResourceImageSource | None,
    source: WebResourceImageSource | None,
    ttl_seconds: float,
) -> WebResourceRef:
    _require_one_image_source(data=data, path=path, image=image, source=source)
    if data is not None or path is not None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web resource rgba32f image source must not include byte data.",
        )
    if source is not None and image is not None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web resource image sources are mutually exclusive.",
        )
    image_source = source if source is not None else image
    if image_source is None:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource rgba32f image source is required."
        )
    pixels = image_source.pixels
    shape = _image_shape(source=image_source, pixels=pixels)
    extra: dict[str, JSONValue] = {
        "format": "rgba32f",
        "width": shape.width,
        "height": shape.height,
        "channels": shape.channels,
    }
    color_space = image_color_space(image_source)
    if color_space is not None:
        extra["colorSpace"] = color_space
    issue = register_float32_foreach_resource(
        Float32ResourceTarget(
            ledger=get_web_resource_ledger(),
            binding=binding,
            resource_id=_normalize_resource_key(key),
        ),
        Float32ForeachPlan(
            source=_ImagePixelsForeachSource(pixels),
            attribute="pixels",
            value_count=shape.value_count,
        ),
        policy=Float32ResourcePolicy(
            kind="image",
            mime=normalize_mime(mime or _RGBA32F_MIME),
            ttl_seconds=ttl_seconds,
            extra=extra,
        ),
    )
    return _public_ref(issue.ref)


def _register_blender_image_bytes(
    *,
    binding: WebResourceBinding,
    key: str,
    mime: str,
    image: WebResourceImageSource,
    ttl_seconds: float,
) -> WebResourceRef:
    requested_mime = normalize_mime(mime)
    original_path = blender_image_original_path(image)
    original_error: WebSessionError | None = None
    if original_path is not None:
        try:
            descriptor = describe_image_file(path=original_path, mime=requested_mime)
        except WebSessionError as exc:
            original_error = exc
        else:
            return _register_image_file(
                binding=binding,
                key=key,
                descriptor=descriptor,
                ttl_seconds=ttl_seconds,
                extra=image_source_ref_extra(descriptor=descriptor, image=image, publish_source="original"),
            )
    if not mime_allows_png_export(requested_mime):
        if original_error is not None:
            raise original_error
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web resource image cannot be exported as the requested MIME.",
        )
    return _register_exported_blender_image(
        binding=binding,
        key=key,
        image=image,
        ttl_seconds=ttl_seconds,
        original_error=original_error,
    )


def _register_exported_blender_image(
    *,
    binding: WebResourceBinding,
    key: str,
    image: WebResourceImageSource,
    ttl_seconds: float,
    original_error: WebSessionError | None = None,
) -> WebResourceRef:
    fd, raw_path = tempfile.mkstemp(prefix="nexus_web_image_", suffix=".png")
    os.close(fd)
    export_path = Path(raw_path)
    try:
        export_blender_image_png(image, export_path)
        descriptor = describe_image_file(path=export_path, mime=PNG_MIME)
        return _register_image_file(
            binding=binding,
            key=key,
            descriptor=descriptor,
            ttl_seconds=ttl_seconds,
            extra=image_source_ref_extra(
                descriptor=descriptor,
                image=image,
                publish_source="export",
                original_error=original_error,
            ),
        )
    except WebSessionError:
        raise
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web resource image export failed.",
        ) from exc
    finally:
        try:
            export_path.unlink()
        except FileNotFoundError:
            pass


def _register_image_file(
    *,
    binding: WebResourceBinding,
    key: str,
    descriptor: ImageFileDescriptor,
    ttl_seconds: float,
    extra: dict[str, JSONValue] | None = None,
) -> WebResourceRef:
    issue = get_web_resource_ledger().register_data_file(
        binding=binding,
        resource_id=_normalize_resource_key(key),
        kind="image",
        mime=descriptor.mime,
        byte_length=descriptor.byte_length,
        writer=copy_validated_image_file_writer(descriptor),
        ttl_seconds=ttl_seconds,
        extra=extra or image_source_ref_extra(descriptor=descriptor),
    )
    return _public_ref(issue.ref)


def _binding_for_resource(*, client_context: object, window_key: str | None) -> WebResourceBinding:
    context = require_web_client_context(client_context)
    return binding_from_session(_session_for_resource(context, window_key=window_key))


def _session_for_resource(context: WebClientContextLike, *, window_key: str | None) -> WebSessionInfo:
    context.require_active(operation="register Web resource")
    provider_context = current_state_provider_context()
    if provider_context is not None:
        if provider_context.plugin_id == context.plugin_id and provider_context.client_key == context.client_key:
            normalized_window_key = _normalize_optional_window_key(window_key)
            if normalized_window_key is not None and provider_context.window_key != normalized_window_key:
                raise WebSessionError(
                    WebSessionErrorCode.INVALID_SESSION_REQUEST,
                    "Web resource window_key must match the current state provider window.",
                )
            return _session_by_id(
                provider_context.session_id,
                plugin_id=context.plugin_id,
                client_key=context.client_key,
                window_key=provider_context.window_key,
                document_id=provider_context.document_id,
                surface_id=provider_context.surface_id,
            )
    return _session_for_window(context, window_key=window_key)


def _session_for_window(context: WebClientContextLike, *, window_key: str | None) -> WebSessionInfo:
    from ...gateway.sessions import list_active_sessions

    normalized_window_key = _normalize_optional_window_key(window_key)
    sessions = [
        session
        for session in list_active_sessions()
        if (
            session.plugin_id == context.plugin_id
            and session.client_key == context.client_key
            and session.document_id is not None
        )
    ]
    if normalized_window_key is not None:
        matching = [session for session in sessions if session.window_key == normalized_window_key]
        if not matching:
            raise WebSessionError(WebSessionErrorCode.WEB_WINDOW_SESSION_MISSING, "Web window has no active session.")
        return _session_by_id(
            matching[0].session_id,
            plugin_id=context.plugin_id,
            client_key=context.client_key,
            window_key=normalized_window_key,
            document_id=matching[0].document_id,
            surface_id=matching[0].surface_id,
        )
    if not sessions:
        raise WebSessionError(WebSessionErrorCode.WEB_WINDOW_SESSION_MISSING, "Web client has no active Web window.")
    if len(sessions) > 1:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web resource window_key is required when a client owns multiple active windows.",
        )
    session = sessions[0]
    return _session_by_id(
        session.session_id,
        plugin_id=context.plugin_id,
        client_key=context.client_key,
        window_key=session.window_key,
        document_id=session.document_id,
        surface_id=session.surface_id,
    )


def _session_by_id(
    session_id: str,
    *,
    plugin_id: str,
    client_key: str,
    window_key: str | None,
    document_id: str | None,
    surface_id: str | None,
) -> WebSessionInfo:
    from ...gateway.sessions import get_session

    session = get_session(session_id)
    if session is None:
        raise WebSessionError(WebSessionErrorCode.TARGET_SESSION_NOT_FOUND, "Web session was not found.")
    if session.plugin_id != plugin_id or session.client_key != client_key:
        raise WebSessionError(WebSessionErrorCode.WEB_WINDOW_CLIENT_MISMATCH, "Web session belongs to another client.")
    if window_key is not None and session.window_key != window_key:
        raise WebSessionError(WebSessionErrorCode.BROWSER_SESSION_MISMATCH, "Web session window changed.")
    if document_id is not None and session.document_id != document_id:
        raise WebSessionError(WebSessionErrorCode.TARGET_SESSION_NOT_FOUND, "Web document is no longer current.")
    if surface_id is not None and session.surface_id != surface_id:
        raise WebSessionError(WebSessionErrorCode.BROWSER_SESSION_MISMATCH, "Web session surface changed.")
    if session.document_id is None:
        raise WebSessionError(WebSessionErrorCode.WEB_WINDOW_SESSION_MISSING, "Web session has no active document.")
    return session


def _image_shape(*, source: WebResourceImageSource, pixels: WebResourceImagePixels) -> _ImageShape:
    size = source.size
    if len(size) < 2:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource image source size is invalid.")
    width = _positive_int(size[0], label="width")
    height = _positive_int(size[1], label="height")
    raw_length = _pixels_length(pixels)
    pixel_count = width * height
    if raw_length <= 0 or raw_length % pixel_count != 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource image pixels length is invalid."
        )
    channels = raw_length // pixel_count
    if channels != _RGBA_CHANNELS:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource image source must be RGBA.")
    return _ImageShape(width=width, height=height, channels=channels, value_count=raw_length)


def _require_one_image_source(
    *,
    data: bytes | bytearray | memoryview | None,
    path: Path | str | None,
    image: WebResourceImageSource | None,
    source: WebResourceImageSource | None,
) -> None:
    count = sum(item is not None for item in (data, path, image, source))
    if count != 1:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST,
            "Web resource image requires exactly one source.",
        )


def _pixels_length(pixels: WebResourceImagePixels) -> int:
    raw = len(pixels)
    if isinstance(raw, bool) or raw <= 0:
        raise WebSessionError(
            WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource image pixels length is invalid."
        )
    return raw


def _positive_int(value: object, *, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, f"Web resource image {label} is invalid.")
    return value


def _normalize_format(value: object) -> _ImageFormat:
    if value == "bytes" or value == "rgba32f":
        return cast(_ImageFormat, value)
    raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource image format is invalid.")


def _normalize_ttl(value: object | None) -> float:
    if value is None:
        return DEFAULT_RESOURCE_TTL_SECONDS
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource TTL must be positive.")
    ttl = float(value)
    if not math.isfinite(ttl) or ttl <= 0:
        raise WebSessionError(WebSessionErrorCode.INVALID_SESSION_REQUEST, "Web resource TTL must be positive.")
    return ttl


def _normalize_resource_key(value: str) -> str:
    return normalize_token(value, label="resource_key")


def _normalize_optional_window_key(value: str | None) -> str | None:
    return None if value is None else normalize_token(value, label="window_key")


def _public_ref(ref: WebUIResourceRef) -> WebResourceRef:
    return resource_ref_to_json(ref)


__all__ = [
    "public_resource_ref",
    "register_public_bytes_resource",
    "register_public_file_resource",
    "register_public_image_resource",
    "register_public_mesh_resource",
]
