"""Deterministic source-template loading for build-time artifacts."""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Final

_PLACEHOLDER_PATTERN: Final = re.compile(r"__[A-Z][A-Z0-9_]*__")


def load_template(template_root: Path, name: str) -> str:
    """Load one repository-owned UTF-8/LF template."""

    source = (template_root / name).read_bytes().decode("utf-8")
    if source.startswith("\ufeff"):
        raise ValueError(f"Template must not contain a UTF-8 BOM: {name}")
    if "\r" in source:
        raise ValueError(f"Template must use LF newlines: {name}")
    if not source.endswith("\n") or source.endswith("\n\n"):
        raise ValueError(f"Template must end with exactly one newline: {name}")
    return source


def render_template(source: str, replacements: Mapping[str, str]) -> str:
    """Replace an explicit, single-use set of template placeholders."""

    placeholders = _PLACEHOLDER_PATTERN.findall(source)
    expected = set(placeholders)
    provided = set(replacements)
    if expected != provided:
        missing = sorted(expected - provided)
        unexpected = sorted(provided - expected)
        raise ValueError(f"Template placeholder mismatch: missing={missing}, unexpected={unexpected}")
    for placeholder in expected:
        occurrences = placeholders.count(placeholder)
        if occurrences != 1:
            raise ValueError(f"Template placeholder {placeholder} occurs {occurrences} times")
    rendered = source
    for placeholder in sorted(expected):
        rendered = rendered.replace(placeholder, replacements[placeholder])
    return rendered


__all__ = ["load_template", "render_template"]
