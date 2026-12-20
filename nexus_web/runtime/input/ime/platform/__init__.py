"""Platform IME collection layer for the Web runtime.

Hosts platform implementations (``macos/`` and ``windows/``) plus their shared
contracts and helpers. This package exposes a thin platform-selecting facade;
platform backends are imported lazily so importing the package on other hosts
(or at module-collection time) never loads native libraries. Importing this
package pulls in no Blender runtime symbols.
"""

from __future__ import annotations

from .....contracts.platform import is_macos, is_windows
from .protocols import (
    IMEBindContext,
    IMECompositionRect,
    IMEServicePort,
    IMETextDocumentSnapshot,
)


def get_platform_ime() -> IMEServicePort | None:
    """Return the singleton platform IME service for the current platform."""
    if is_macos():
        from .macos.service import MacOSPlatformIME

        return MacOSPlatformIME()
    if is_windows():
        from .windows.service import WindowsIMEService

        return WindowsIMEService()
    return None


def prepare_platform_bind_context(*, area_key: tuple[int, int]) -> None:
    """Snapshot platform IME context before binding."""
    if is_macos():
        from .macos.service import prepare_bind_context

        prepare_bind_context(area_key=area_key)
        return
    if is_windows():
        from .windows.service import prepare_bind_context

        prepare_bind_context(area_key=area_key)
        return


def clear_platform_bind_context(*, window_ptr: int) -> None:
    """Drop cached platform IME context for a window."""
    if is_macos():
        from .macos.service import clear_window_bind_context

        clear_window_bind_context(window_ptr=window_ptr)
        return
    if is_windows():
        from .windows.service import clear_window_bind_context

        clear_window_bind_context(window_ptr=window_ptr)
        return


def shutdown_existing_platform_ime() -> None:
    """Stop a created platform service without constructing one."""

    if is_macos():
        from .macos.service import shutdown_existing_macos_ime_service

        shutdown_existing_macos_ime_service()
        return
    if is_windows():
        from .windows.service import shutdown_existing_windows_ime_service

        shutdown_existing_windows_ime_service()


__all__ = [
    "IMEBindContext",
    "IMECompositionRect",
    "IMEServicePort",
    "IMETextDocumentSnapshot",
    "clear_platform_bind_context",
    "get_platform_ime",
    "prepare_platform_bind_context",
    "shutdown_existing_platform_ime",
]
