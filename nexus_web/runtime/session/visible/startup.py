"""Startup preparation for Web sessions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from ....cef.protocol import validate_control_token
from ....contracts.availability import WebRuntimePackageStatus
from ....contracts.errors import WebSessionError, WebSessionErrorCode
from ....contracts.session import WebSessionInfo, WebSessionRequest
from ....identity.paths import WebDataScope
from ....native.platforms import NativeBridgePlatform
from ...availability.package import RuntimePackageCheck
from ...source.permissions import validate_web_source
from ...source.resource_resolver import resolve_web_source
from ...window_target import create_web_window_target
from ..error_codes import (
    native_bridge_session_error_code,
    runtime_package_session_error_code,
)
from ..state.records import _SHARED_HELPER_KEY
from ..state.request_validation import browser_state_key
from ..state.store import WebSessionStore

NativeSymbolResolver = Callable[
    [Path, NativeBridgePlatform],
    tuple[WebSessionErrorCode, str] | None,
]
NativePlatformResolver = Callable[[], NativeBridgePlatform | None]
RuntimePackageResolver = Callable[[Path, NativeBridgePlatform], RuntimePackageCheck]


class NativeBridgeSelfCheckLike(Protocol):
    @property
    def max_slots(self) -> int: ...


class NativeBridgeCheckLike(Protocol):
    @property
    def available(self) -> bool: ...

    @property
    def code(self) -> str: ...

    @property
    def message(self) -> str: ...

    @property
    def self_check(self) -> NativeBridgeSelfCheckLike | None: ...


NativeBridgeChecker = Callable[[Path, NativeBridgePlatform], NativeBridgeCheckLike]


@dataclass(frozen=True, slots=True)
class PreparedSessionStartup:
    """Validated facts needed to allocate a session or visible surface."""

    request: WebSessionRequest
    layout: NativeBridgePlatform
    runtime_package: RuntimePackageCheck


@dataclass(slots=True)
class SessionStartupCoordinator:
    """Prepare session requests before helper/native resources are allocated."""

    session_store: WebSessionStore
    native_platform_resolver: NativePlatformResolver
    native_bridge_checker: NativeBridgeChecker
    runtime_package_resolver: RuntimePackageResolver
    native_symbol_resolver: NativeSymbolResolver

    def prepare(
        self,
        request: WebSessionRequest,
        *,
        web_root: Path,
        ignore_duplicate_session_id: str | None = None,
    ) -> PreparedSessionStartup | WebSessionInfo:
        duplicate = self._duplicate_window_error(
            request,
            ignore_session_id=ignore_duplicate_session_id,
        )
        if duplicate is not None:
            return duplicate
        prepared_request = self._prepare_request_or_error(request)
        if isinstance(prepared_request, WebSessionInfo):
            return prepared_request
        request = prepared_request
        layout = self.current_platform()
        if layout is None:
            return self.session_store.create_error_session(
                request,
                code=WebSessionErrorCode.PLATFORM_UNSUPPORTED,
                message="Web is not available on this platform.",
            )
        native_bridge = self.native_bridge_checker(web_root, layout)
        if not native_bridge.available:
            return self.session_store.create_error_session(
                request,
                code=native_bridge_session_error_code(native_bridge.code),
                message=native_bridge.message,
            )
        if native_bridge.self_check is not None:
            self.session_store.configure_max_slots(native_bridge.self_check.max_slots)

        runtime_package = self.check_runtime_package(web_root, layout)
        if runtime_package.info.status != WebRuntimePackageStatus.AVAILABLE:
            return self.session_store.create_error_session(
                request,
                code=runtime_package_session_error_code(runtime_package.info.status),
                message=runtime_package.blocker_message,
            )
        symbol_error = self.native_symbol_resolver(web_root, layout) if native_bridge.self_check is not None else None
        if symbol_error is not None:
            return self.session_store.create_error_session(
                request,
                code=symbol_error[0],
                message=symbol_error[1],
            )
        return PreparedSessionStartup(request=request, layout=layout, runtime_package=runtime_package)

    def current_platform(self) -> NativeBridgePlatform | None:
        """Resolve the current native platform through the outer runtime seam."""

        return self.native_platform_resolver()

    def check_runtime_package(
        self,
        web_root: Path,
        layout: NativeBridgePlatform,
    ) -> RuntimePackageCheck:
        """Validate one runtime package through the outer runtime seam."""

        return self.runtime_package_resolver(web_root, layout)

    def _duplicate_window_error(
        self,
        request: WebSessionRequest,
        *,
        ignore_session_id: str | None = None,
    ) -> WebSessionInfo | None:
        if not request.window_key:
            return None
        target = create_web_window_target(
            plugin_id=request.plugin_id,
            window_key=request.window_key,
        )
        existing = self.session_store.find_active_window_session(target)
        if existing is None or existing.session_id == ignore_session_id:
            return None
        return self.session_store.create_error_session(
            request,
            code=WebSessionErrorCode.DUPLICATE_WINDOW,
            message=(
                f"WebWindow '{request.window_key}' is already open for plugin "
                f"'{request.plugin_id}'. Close the existing window with "
                f"plugin.window.close('{request.window_key}') before opening a new one."
            ),
        )

    def _prepare_request_or_error(
        self,
        request: WebSessionRequest,
    ) -> WebSessionRequest | WebSessionInfo:
        try:
            return prepare_session_request(request)
        except WebSessionError as exc:
            return self.session_store.create_error_session(
                request,
                code=exc.code,
                message=str(exc),
            )


def data_scope(
    *,
    runtime_id: str,
    browser_state_key: str,
    helper_key: str | None = None,
    process_token: str | None = None,
) -> WebDataScope:
    scope_key = _SHARED_HELPER_KEY if helper_key is None else helper_key
    try:
        validated_browser_state_key = validate_control_token(browser_state_key, label="browser_state_key")
    except ValueError as exc:
        raise WebSessionError(WebSessionErrorCode.INVALID_BROWSER_STATE_KEY, str(exc)) from exc
    return WebDataScope(
        runtime_id=runtime_id,
        helper_key=scope_key,
        browser_state_key=validated_browser_state_key,
        process_token=process_token,
    )


def prepare_session_request(request: WebSessionRequest) -> WebSessionRequest:
    browser_state_key(request)
    validated_source = validate_web_source(request.source)
    source = resolve_web_source(
        client_key=request.client_key,
        plugin_id=request.plugin_id,
        source=validated_source,
    )
    return replace(request, source=source)


__all__ = [
    "PreparedSessionStartup",
    "NativeSymbolResolver",
    "NativeBridgeChecker",
    "NativePlatformResolver",
    "RuntimePackageResolver",
    "SessionStartupCoordinator",
    "browser_state_key",
    "data_scope",
    "prepare_session_request",
]
