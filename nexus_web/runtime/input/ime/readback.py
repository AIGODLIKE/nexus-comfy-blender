"""Bridge-event parsing for local Nexus UI Web helpers."""

from __future__ import annotations

from .commands import WebIMEViewportRect, WebIMEViewportRectSource

_IME_RECT_EVENT_SOURCES: dict[str, WebIMEViewportRectSource] = {
    "ime_rect": WebIMEViewportRectSource.LEGACY,
    "ime_probe_rect": WebIMEViewportRectSource.PROBE,
    "ime_composition_rect": WebIMEViewportRectSource.COMPOSITION,
}


def parse_ime_viewport_rect_payload(
    payload: str,
    *,
    sequence: int,
    surface_id: str | None,
) -> WebIMEViewportRect | None:
    """Parse an IME viewport rect payload carried by the upstream channel."""

    return _parse_ime_viewport_rect_payload(payload, sequence=sequence, surface_id=surface_id)


def _parse_ime_viewport_rect_payload(
    payload: str,
    *,
    sequence: int,
    surface_id: str | None,
) -> WebIMEViewportRect | None:
    values = payload.split(",")
    if len(values) != 5:
        return None
    source = _IME_RECT_EVENT_SOURCES.get(values[0])
    if source is None:
        return None
    try:
        x = float(values[1])
        y = float(values[2])
        width = float(values[3])
        height = float(values[4])
    except ValueError:
        return None
    if width <= 0.0 or height <= 0.0:
        return None
    return WebIMEViewportRect(
        sequence=sequence,
        x=x,
        y=y,
        width=width,
        height=height,
        surface_id=surface_id,
        source=source,
    )


__all__ = [
    "parse_ime_viewport_rect_payload",
]
