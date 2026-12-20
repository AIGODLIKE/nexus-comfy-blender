"""Shared Web contract types used by declarations, runtime, and diagnostics.

The package root only re-exports declaration types needed by public signatures.
Runtime, helper, session, interaction, native, and diagnostic types stay
importable from their themed submodules for internal code and tests.
"""

from __future__ import annotations

from .source import WebDevServerApp, WebLocalApp, WebRemotePageApp, WebWindowApp
from .window import (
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
    WebWindowPlacementContainer,
    WebWindowPlacementMode,
    WebWindowPlacementName,
    WebWindowSize,
    WebWindowSpec,
)

__all__ = [
    "WebAreaScope",
    "WebAreaTarget",
    "WebBrowserStateKind",
    "WebBrowserStateSpec",
    "WebDevServerApp",
    "WebExistingPolicy",
    "WebExternalFileGesture",
    "WebExternalFilesSpec",
    "WebLocalApp",
    "WebRemotePageApp",
    "WebResourceExportsSpec",
    "WebResourceIOSpec",
    "WebResourceImportSource",
    "WebResourceImportsSpec",
    "WebResourceOverwritePolicy",
    "WebWindowApp",
    "WebWindowOverflowMode",
    "WebWindowPlacement",
    "WebWindowPlacementContainer",
    "WebWindowPlacementMode",
    "WebWindowPlacementName",
    "WebWindowSize",
    "WebWindowSpec",
]
