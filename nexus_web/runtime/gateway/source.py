"""Source planning, resource roots, and permission operations for the runtime gateway."""

from __future__ import annotations

from ..source.permissions import (
    normalize_browser_navigation_url,
    validate_browser_navigation_url,
    validate_web_source,
    validate_window_size,
)
from ..source.resource_resolver import register_web_resource_root
from ..source.window_source import clear_window_source, create_window_source, create_window_source_plan

__all__ = [
    "clear_window_source",
    "create_window_source",
    "create_window_source_plan",
    "normalize_browser_navigation_url",
    "register_web_resource_root",
    "validate_browser_navigation_url",
    "validate_web_source",
    "validate_window_size",
]
