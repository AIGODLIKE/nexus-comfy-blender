# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Public declaration namespace for Nexus Web windows."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from . import api as _api
from ._public_conversion import raise_web_operation_error
from .contracts.source import WebDevServerApp, WebLocalApp, WebRemotePageApp, WebWindowApp
from .contracts.window import (
    WebAreaScope,
    WebAreaTarget,
    WebBrowserStateKind,
    WebBrowserStateSpec,
    WebExistingPolicy,
    WebExternalFileGesture,
    WebExternalFilesSpec,
    WebResourceExportsSpec,
    WebResourceImportSource,
    WebResourceImportsSpec,
    WebResourceIOSpec,
    WebResourceOverwritePolicy,
    WebWindowOverflowMode,
    WebWindowPlacement,
    WebWindowSize,
    WebWindowSpec,
)

_T = TypeVar("_T")


def window_size(
    initial: tuple[int, int],
    *,
    minimum: tuple[int, int] | None = None,
    maximum: tuple[int, int] | None = None,
    resizable: bool = False,
    auto_fit: bool = False,
    avoid_side_panels: bool | None = None,
) -> WebWindowSize:
    """Declare the host-side size policy for a Nexus Web window."""

    return _public_declaration(
        lambda: _api.window_size(
            initial,
            minimum=minimum,
            maximum=maximum,
            resizable=resizable,
            auto_fit=auto_fit,
            avoid_side_panels=avoid_side_panels,
        )
    )


def window_fill(
    *,
    minimum: tuple[int, int] | None = None,
    maximum: tuple[int, int] | None = None,
    avoid_side_panels: bool = False,
) -> WebWindowSize:
    """Declare a host-managed Area-filling size policy for a Nexus Web window."""

    return _public_declaration(
        lambda: _api.window_fill(
            minimum=minimum,
            maximum=maximum,
            avoid_side_panels=avoid_side_panels,
        )
    )


def window_placement(
    placement: str,
    *,
    margin: int | float | tuple[int | float, int | float] = 0,
    offset: tuple[int | float, int | float] = (0, 0),
    padding: int | float = 8,
    overflow: WebWindowOverflowMode = "shift",
    stick: bool = False,
) -> WebWindowPlacement:
    """Declare an Area-relative WebWindow placement such as ``"top_right"``."""

    return _public_declaration(
        lambda: _api.window_placement(
            placement,
            margin=margin,
            offset=offset,
            padding=padding,
            overflow=overflow,
            stick=stick,
        )
    )


def window_position(
    x: int | float,
    y: int | float,
    *,
    padding: int | float = 8,
    overflow: WebWindowOverflowMode = "shift",
    stick: bool = False,
) -> WebWindowPlacement:
    """Declare the precise-coordinate escape hatch for a WebWindow."""

    return _public_declaration(
        lambda: _api.window_position(
            x,
            y,
            padding=padding,
            overflow=overflow,
            stick=stick,
        )
    )


def local_app(
    path: str,
    *,
    root: Path | str | None = None,
    auto_reload: bool = False,
) -> WebLocalApp:
    """Declare a local plugin-owned Web app without starting WebRuntime.

    ``auto_reload=True`` reloads an open local page without browser cache
    after changes under its resource root settle. The reload is a full page
    load: DOM state, input values, scroll position, and JavaScript memory may
    reset, and no fixed refresh latency is guaranteed.
    """

    return _public_declaration(lambda: _api.local_app(path, root=root, auto_reload=auto_reload))


def dev_server(
    url: str,
) -> WebDevServerApp:
    """Declare a loopback dev-server URL as a page source."""

    return _public_declaration(lambda: _api.dev_server(url))


def remote_page(
    url: str,
) -> WebRemotePageApp:
    """Declare a public HTTPS page as a page source."""

    return _public_declaration(lambda: _api.remote_page(url))


def browser_state(
    kind: WebBrowserStateKind = "plugin",
    name: str | None = None,
) -> WebBrowserStateSpec:
    """Declare the browser-state scope for a WebWindow."""

    return _public_declaration(lambda: _api.browser_state(kind, name))


def area_target(
    scope: WebAreaScope = "current",
    *,
    area_type: str | None = None,
    space_type: str | None = None,
    tree_type: str | None = None,
    existing: WebExistingPolicy = "error",
) -> WebAreaTarget:
    """Declare which Blender Area targets an ``open_window`` call should use."""

    return _public_declaration(
        lambda: _api.area_target(
            scope,
            area_type=area_type,
            space_type=space_type,
            tree_type=tree_type,
            existing=existing,
        )
    )


def external_files(
    *,
    accept: tuple[str, ...] = WebExternalFilesSpec().accept,
    gestures: tuple[WebExternalFileGesture, ...] = ("drop", "paste"),
    max_files: int = 16,
    max_file_bytes: int = 10 * 1024 * 1024,
    max_batch_bytes: int = 64 * 1024 * 1024,
) -> WebExternalFilesSpec:
    """Declare user-initiated external file import for one Web window."""

    return _public_declaration(
        lambda: _api.external_files(
            accept=accept,
            gestures=gestures,
            max_files=max_files,
            max_file_bytes=max_file_bytes,
            max_batch_bytes=max_batch_bytes,
        )
    )


def resource_imports(
    *,
    accept: tuple[str, ...] = WebResourceImportsSpec().accept,
    sources: tuple[WebResourceImportSource, ...] = ("drop", "paste_files"),
    max_files: int = 16,
    max_file_bytes: int = 10 * 1024 * 1024,
    max_batch_bytes: int = 64 * 1024 * 1024,
    directory_recursive: bool = False,
    max_directory_files: int = 256,
) -> WebResourceImportsSpec:
    """Declare the import side of a Web window's Resource IO policy."""

    return _public_declaration(
        lambda: _api.resource_imports(
            accept=accept,
            sources=sources,
            max_files=max_files,
            max_file_bytes=max_file_bytes,
            max_batch_bytes=max_batch_bytes,
            directory_recursive=directory_recursive,
            max_directory_files=max_directory_files,
        )
    )


def resource_exports(
    *,
    accept: tuple[str, ...] = WebResourceExportsSpec().accept,
    max_file_bytes: int = 64 * 1024 * 1024,
    max_batch_bytes: int = 192 * 1024 * 1024,
    overwrite: WebResourceOverwritePolicy = "confirm",
) -> WebResourceExportsSpec:
    """Declare the export (save-to-local) side of a Resource IO policy."""

    return _public_declaration(
        lambda: _api.resource_exports(
            accept=accept,
            max_file_bytes=max_file_bytes,
            max_batch_bytes=max_batch_bytes,
            overwrite=overwrite,
        )
    )


def resource_io(
    *,
    imports: WebResourceImportsSpec | None = None,
    exports: WebResourceExportsSpec | None = None,
) -> WebResourceIOSpec:
    """Combine import and export policy into one Resource IO declaration."""

    return _public_declaration(lambda: _api.resource_io(imports=imports, exports=exports))


def window(
    app: WebWindowApp,
    *,
    size: WebWindowSize,
    title: str | None = None,
    placement: WebWindowPlacement | None = None,
    browser_state: WebBrowserStateSpec | None = None,
    transparent: bool | None = None,
    external_files: WebExternalFilesSpec | None = None,
    resource_io: WebResourceIOSpec | None = None,
    debug_label: str | None = None,
) -> WebWindowSpec:
    """Combine a page source and host policy into one WebWindowSpec."""

    return _public_declaration(
        lambda: _api.window(
            app,
            size=size,
            title=title,
            placement=placement,
            browser_state=browser_state,
            transparent=transparent,
            external_files=external_files,
            resource_io=resource_io,
            debug_label=debug_label,
        )
    )


def _public_declaration(call: Callable[[], _T]) -> _T:
    try:
        return call()
    except (RuntimeError, ValueError, TypeError) as exc:
        raise_web_operation_error(exc)


__all__ = [
    "area_target",
    "browser_state",
    "dev_server",
    "external_files",
    "local_app",
    "remote_page",
    "resource_exports",
    "resource_imports",
    "resource_io",
    "window",
    "window_fill",
    "window_placement",
    "window_position",
    "window_size",
]
