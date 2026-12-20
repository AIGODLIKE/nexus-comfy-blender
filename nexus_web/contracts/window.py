"""Window declaration, geometry, and placement contracts for Web."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, TypeAlias

from .interaction import WebDragRegionMode, WebHitTestMode

if TYPE_CHECKING:
    from .source import WebWindowApp

WebBrowserStateKind = Literal["plugin", "client", "window", "ephemeral", "named"]
WebAreaScope: TypeAlias = Literal["current", "same_type"]
WebExistingPolicy: TypeAlias = Literal["error", "reuse"]
WebExternalFileGesture: TypeAlias = Literal["drop", "paste"]


@dataclass(frozen=True, slots=True)
class WebWindowRect:
    """Current Web rectangle in UI-local coordinates."""

    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class WebBackingPixelSize:
    """Current Web backing pixel size."""

    width: int
    height: int


@dataclass(frozen=True, slots=True)
class WebViewportSize:
    """Current CEF/CSS viewport size."""

    width: int
    height: int


@dataclass(frozen=True, slots=True)
class WebWindowHTMLHints:
    """Window hints declared by a trusted local HTML page."""

    transparent: bool | None = None


@dataclass(frozen=True, slots=True)
class WebInteractionPolicy:
    """Host-visible Web interaction policy."""

    transparent: bool = False
    hit_test: WebHitTestMode = WebHitTestMode.RECTANGLE
    drag_region: WebDragRegionMode = WebDragRegionMode.NONE


@dataclass(frozen=True, slots=True)
class WebBrowserStateSpec:
    """Declarative browser-state scope used by Nexus Web windows."""

    kind: WebBrowserStateKind = "plugin"
    name: str | None = None


@dataclass(frozen=True, slots=True)
class WebAreaTarget:
    """Declarative Area target policy for one Web window open call."""

    scope: WebAreaScope = "current"
    area_type: str | None = None
    space_type: str | None = None
    tree_type: str | None = None
    existing: WebExistingPolicy = "error"


@dataclass(frozen=True, slots=True)
class WebExternalFilesSpec:
    """Host policy for user-initiated external file import."""

    accept: tuple[str, ...] = (
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/gif",
        "image/svg+xml",
    )
    gestures: tuple[WebExternalFileGesture, ...] = ("drop", "paste")
    max_files: int = 16
    max_file_bytes: int = 10 * 1024 * 1024
    max_batch_bytes: int = 64 * 1024 * 1024


WebResourceImportSource: TypeAlias = Literal[
    "drop",
    "paste_files",
    "paste_image",
    "pick_files",
    "import_directory",
]
WebResourceOverwritePolicy: TypeAlias = Literal["confirm", "overwrite", "rename", "error"]


@dataclass(frozen=True, slots=True)
class WebResourceImportsSpec:
    """Host policy for user-initiated local resource import into a Web window."""

    accept: tuple[str, ...] = (
        "image/png",
        "image/jpeg",
        "image/webp",
        "image/gif",
        "image/svg+xml",
    )
    sources: tuple[WebResourceImportSource, ...] = ("drop", "paste_files")
    max_files: int = 16
    max_file_bytes: int = 10 * 1024 * 1024
    max_batch_bytes: int = 64 * 1024 * 1024
    directory_recursive: bool = False
    max_directory_files: int = 256


@dataclass(frozen=True, slots=True)
class WebResourceExportsSpec:
    """Host policy for saving Web content back to the local machine."""

    accept: tuple[str, ...] = (
        "image/png",
        "image/jpeg",
        "application/json",
        "text/plain",
        "application/octet-stream",
    )
    max_file_bytes: int = 64 * 1024 * 1024
    max_batch_bytes: int = 192 * 1024 * 1024
    overwrite: WebResourceOverwritePolicy = "confirm"


@dataclass(frozen=True, slots=True)
class WebResourceIOSpec:
    """Unified local resource interaction policy for one Web window."""

    imports: WebResourceImportsSpec | None = None
    exports: WebResourceExportsSpec | None = None


WebWindowPlacementMode: TypeAlias = Literal["placement", "position"]
WebWindowPlacementName: TypeAlias = Literal[
    "top_left",
    "top",
    "top_right",
    "left",
    "center",
    "right",
    "bottom_left",
    "bottom",
    "bottom_right",
]
WebWindowOverflowMode: TypeAlias = Literal["none", "shift"]
WebWindowPlacementContainer: TypeAlias = Literal["area"]


@dataclass(frozen=True, slots=True)
class WebWindowSize:
    """Host-side window size policy for a Nexus Web window declaration.

    ``initial`` is the preferred viewport size. ``auto_fit=True`` limits it to
    available editor space; ``resizable=True`` independently enables edge
    gestures. Bounds constrain both. The page remains responsible for layout.
    """

    initial: tuple[int, int]
    minimum: tuple[int, int] | None = None
    maximum: tuple[int, int] | None = None
    resizable: bool = False
    auto_fit: bool = False
    avoid_side_panels: bool | None = field(default=None, metadata={"omit_if_none": True})
    fill_area: bool | None = field(default=None, metadata={"omit_if_none": True})


@dataclass(frozen=True, slots=True)
class WebWindowPlacement:
    """Host-side initial placement policy for a Nexus Web window declaration.

    ``mode="placement"`` describes an Area-relative intent such as
    ``"top_right"``. ``mode="position"`` is the precise-coordinate escape hatch.
    The host owns this object because HTML cannot know the target Blender Area.
    """

    mode: WebWindowPlacementMode
    placement: WebWindowPlacementName | None = None
    position: tuple[float, float] | None = None
    container: WebWindowPlacementContainer = "area"
    margin: tuple[float, float] = (0.0, 0.0)
    offset: tuple[float, float] = (0.0, 0.0)
    padding: float = 8.0  # min gap to the Area edge, in UI pixels (not CSS px)
    # "shift" nudges the window back inside the Area on overflow; "none" leaves it
    overflow: WebWindowOverflowMode = "shift"
    stick: bool = False


@dataclass(frozen=True, slots=True)
class WebWindowSpec:
    """Stable window-level declaration for a Nexus Web window.

    A spec carries exactly the facts that make a window identifiable
    and reusable across reloads; per-call context (current client,
    optional area, ``on_close``) is supplied by the Web window host.
    The plugin author only constructs the spec; the host combines it
    with the resolved client context to derive ``window_id``,
    ``surface_id``, ``session_id`` and ``document_id``.
    """

    app: WebWindowApp
    size: WebWindowSize
    title: str | None = None
    placement: WebWindowPlacement | None = None
    browser_state: WebBrowserStateSpec | None = None
    transparent: bool | None = None
    external_files: WebExternalFilesSpec | None = None
    resource_io: WebResourceIOSpec | None = None
    debug_label: str | None = None
