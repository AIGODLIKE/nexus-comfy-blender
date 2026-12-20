"""Parse Web window hints from local HTML documents.

The single source of truth for the meta tag is here so the same parser
is shared between Web window source planning (which reads the local
resource root registered for a plugin) and the dev panel (which reads
the demo pages it ships). Remote pages and dev servers are explicitly
out of scope — the helper fetches them itself and we do not want the
host to read the bytes.
"""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
from typing import TYPE_CHECKING

from ..._typing import override

if TYPE_CHECKING:
    from ...contracts.window import WebWindowHTMLHints

_SIZE_META_NAME = "nexus-web-window-size"
_TRANSPARENT_META_NAME = "nexus-web-window-transparent"
# 16KB is comfortably larger than any real <head> section; reading the whole
# file just to find a <meta> tag would be wasteful for large HTML bundles.
_MAX_HEAD_BYTES = 16 * 1024


class WebWindowHTMLMetaError(ValueError):
    """Raised when an HTML meta tag declares invalid Web window hints."""


class _WebWindowMetaParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.size_contents: list[str] = []
        self.transparent_contents: list[str] = []
        self._in_head = False
        self._head_seen = False

    @override
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        normalized_tag = tag.lower()
        if normalized_tag == "head":
            self._in_head = True
            self._head_seen = True
            return
        if normalized_tag == "body":
            self._in_head = False
            self._head_seen = True
            return
        if normalized_tag != "meta" or (self._head_seen and not self._in_head):
            return
        attr_map = {name.lower(): value for name, value in attrs}
        name = attr_map.get("name")
        content = attr_map.get("content")
        if name is None or content is None:
            return
        normalized_name = name.strip().lower()
        if normalized_name == _SIZE_META_NAME:
            self.size_contents.append(content.strip())
        elif normalized_name == _TRANSPARENT_META_NAME:
            self.transparent_contents.append(content.strip())

    @override
    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "head":
            self._in_head = False


def parse_web_window_hints_strict(html_text: str) -> WebWindowHTMLHints:
    """Return strict Web window hints declared in ``<head>``."""

    from ...contracts.window import WebWindowHTMLHints

    if not html_text:
        return WebWindowHTMLHints()
    parser = _WebWindowMetaParser()
    parser.feed(html_text[:_MAX_HEAD_BYTES])
    size_content = _single_strict(parser.size_contents, meta_name=_SIZE_META_NAME)
    if size_content is not None:
        raise WebWindowHTMLMetaError(
            f"Web window <meta name={_SIZE_META_NAME!r}> is retired; declare the host window size with "
            "web.window(size=web.window_size((width, height)))."
        )
    transparent_content = _single_strict(
        parser.transparent_contents,
        meta_name=_TRANSPARENT_META_NAME,
    )
    transparent = None if transparent_content is None else _parse_transparent_content(transparent_content, strict=True)
    return WebWindowHTMLHints(transparent=transparent)


def _single_strict(values: list[str], *, meta_name: str) -> str | None:
    if not values:
        return None
    if len(values) > 1:
        raise WebWindowHTMLMetaError(f"Web window <meta name={meta_name!r}> must be declared at most once.")
    return values[0]


def _parse_transparent_content(content: str, *, strict: bool) -> bool | None:
    normalized = content.strip().lower()
    if normalized in {"true", "1", "yes"}:
        return True
    if normalized in {"false", "0", "no"}:
        return False
    if strict:
        raise WebWindowHTMLMetaError(
            f"Web window <meta name={_TRANSPARENT_META_NAME!r}> content must be true/false, 1/0, or yes/no: {content!r}."
        )
    return None


def read_web_window_hints_strict(path: Path) -> WebWindowHTMLHints:
    """Read and parse strict Web window hints from a local HTML file."""

    try:
        with path.open("r", encoding="utf-8") as handle:
            head = handle.read(_MAX_HEAD_BYTES)
    except UnicodeDecodeError as exc:
        raise WebWindowHTMLMetaError(f"Web window HTML must be valid UTF-8: {path}.") from exc
    return parse_web_window_hints_strict(head)


__all__ = [
    "WebWindowHTMLMetaError",
    "parse_web_window_hints_strict",
    "read_web_window_hints_strict",
]
