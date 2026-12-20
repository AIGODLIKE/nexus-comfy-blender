"""Page-source declaration contracts for Web."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from .window import WebWindowHTMLHints

WebSourceRole = Literal["dev_server", "remote_page"]


class WebSourceKind(StrEnum):
    """Supported source categories for a Web session."""

    LOCAL_PLUGIN = "local_plugin"
    REMOTE_URL = "remote_url"


@dataclass(frozen=True, slots=True)
class WebSourceInfo:
    """Trusted source metadata owned by WebRuntime.

    ``source_role`` is only meaningful for ``REMOTE_URL`` sources:
    it distinguishes a loopback dev server from a public remote page
    for source-shape validation and diagnostics. ``LOCAL_PLUGIN`` sources
    always leave it as ``None``; the kind itself is sufficient to express
    the local origin.
    """

    kind: WebSourceKind
    value: str
    resource_root_id: str | None = None
    source_role: WebSourceRole | None = None


@dataclass(frozen=True, slots=True)
class WebWindowSourcePlan:
    """Side-effect-free source facts for a WebWindow declaration."""

    source: WebSourceInfo
    html_hints: WebWindowHTMLHints | None = None
    local_root: Path | None = None
    local_entry: Path | None = None
    auto_reload: bool = False


@dataclass(frozen=True, slots=True)
class WebLocalApp:
    """Lightweight declaration for a local plugin-owned Web app.

    ``path`` is always relative to a resource root. When ``root`` is
    ``None`` the root defaults to the plugin package directory; when a
    plugin author passes ``root`` explicitly it points at their own local
    page directory. The resource root id is still supplied internally by
    ``create_window_source`` when the plugin author opens the window.
    """

    path: str
    root: Path | str | None = None
    auto_reload: bool = False


@dataclass(frozen=True, slots=True)
class WebDevServerApp:
    """Loopback dev-server declaration used as a page source."""

    url: str


@dataclass(frozen=True, slots=True)
class WebRemotePageApp:
    """Public remote page declaration used as a page source."""

    url: str


WebWindowApp = WebLocalApp | WebDevServerApp | WebRemotePageApp
"""Public page-source union accepted by ``web.local_app`` / ``web.dev_server`` / ``web.remote_page``."""
