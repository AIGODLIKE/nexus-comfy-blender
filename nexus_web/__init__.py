# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Optional Web UI implementation package.

This package is intentionally import-light: importing it must not start a
helper process, import CEF bindings, or load native libraries.
"""

from __future__ import annotations

from . import web
from ._public_conversion import (
    raise_web_operation_error,
    raise_web_runtime_unavailable,
)
from ._public_conversion import (
    web_runtime_status_from_availability as _web_runtime_status_from_availability,
)
from .app import WebBrowser, WebPlugin, bind
from .contracts.drag import WebDragFeedback, WebDragPreview, WebDragState, WebDragTarget, WebDragValidator
from .contracts.errors import NexusWebError
from .extension_lifecycle import register_provider, unregister_provider
from .identity.provider_build import _FROZEN_BUILD as _FROZEN_BUILD
from .public import (
    WebAreaSummary,
    WebBridge,
    WebBridgeActionHandler,
    WebBridgeActionResource,
    WebBridgeContext,
    WebBridgeEvent,
    WebBridgeResource,
    WebBridgeState,
    WebErrorInfo,
    WebErrorKind,
    WebEventPayload,
    WebJSONScalar,
    WebJSONValue,
    WebOperationError,
    WebResourceFileKind,
    WebResourceImageFormat,
    WebResourceImagePixels,
    WebResourceImageSource,
    WebResourceMeshObjectSource,
    WebResourceMeshSource,
    WebResourceRef,
    WebRuntimeStatus,
    WebStateContext,
    WebStateFieldSchema,
    WebStateFieldType,
    WebStateHandler,
    WebStateQuery,
    WebStateSensitivity,
    WebStateShape,
    WebTakenResource,
    WebWindowCloseInstance,
    WebWindowCloseResult,
    WebWindowInstance,
    WebWindowInstanceAction,
    WebWindowOpenResult,
    WebWindowState,
)


def probe_web_runtime_availability() -> WebRuntimeStatus:
    """Return Web runtime availability, loading runtime code lazily."""

    from .availability import probe_web_runtime_availability as _probe_web_runtime_availability

    try:
        return _web_runtime_status_from_availability(_probe_web_runtime_availability())
    except RuntimeError as exc:
        raise_web_operation_error(exc)


def require_web_runtime_available() -> None:
    """Raise when Web runtime is unavailable, loading runtime code lazily."""

    from .availability import probe_web_runtime_availability as _probe_web_runtime_availability

    try:
        availability = _probe_web_runtime_availability()
    except RuntimeError as exc:
        raise_web_operation_error(exc)
    if not availability.available:
        raise_web_runtime_unavailable(availability)


__all__ = [
    "NexusWebError",
    "WebAreaSummary",
    "WebBridge",
    "WebBridgeActionHandler",
    "WebBridgeActionResource",
    "WebBridgeContext",
    "WebBridgeEvent",
    "WebBridgeResource",
    "WebBridgeState",
    "WebBrowser",
    "WebDragPreview",
    "WebDragFeedback",
    "WebDragValidator",
    "WebDragState",
    "WebDragTarget",
    "WebErrorInfo",
    "WebErrorKind",
    "WebEventPayload",
    "WebJSONScalar",
    "WebJSONValue",
    "WebOperationError",
    "WebPlugin",
    "WebResourceFileKind",
    "WebResourceImageFormat",
    "WebResourceImagePixels",
    "WebResourceImageSource",
    "WebResourceMeshObjectSource",
    "WebResourceMeshSource",
    "WebResourceRef",
    "WebRuntimeStatus",
    "WebStateContext",
    "WebStateFieldSchema",
    "WebStateFieldType",
    "WebStateHandler",
    "WebStateQuery",
    "WebStateSensitivity",
    "WebStateShape",
    "WebTakenResource",
    "WebWindowCloseInstance",
    "WebWindowCloseResult",
    "WebWindowInstance",
    "WebWindowInstanceAction",
    "WebWindowOpenResult",
    "WebWindowState",
    "bind",
    "probe_web_runtime_availability",
    "register_provider",
    "require_web_runtime_available",
    "unregister_provider",
    "web",
]
