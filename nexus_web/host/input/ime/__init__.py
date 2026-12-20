"""Formal Web host IME composition and candidate positioning."""

from __future__ import annotations

from .candidate import (
    COMPOSITION_RECT_SOURCES,
    COMPOSITION_SEED_RECT_SOURCES,
    IDLE_PROBE_RECT_SOURCES,
    PROBE_RECT_SOURCES,
)
from .contracts import (
    WebHostIMECandidateRect,
    WebHostIMEDispatchResult,
    WebHostIMEPort,
    WebHostIMEProbeResult,
)
from .dispatch import (
    commit_web_host_ime_text,
    dispatch_web_host_ime_command,
    refresh_web_host_ime_candidate_rect,
    set_web_host_ime_composition,
)
from .port import GatewayWebHostIMEPort

__all__ = [
    "COMPOSITION_RECT_SOURCES",
    "COMPOSITION_SEED_RECT_SOURCES",
    "GatewayWebHostIMEPort",
    "IDLE_PROBE_RECT_SOURCES",
    "PROBE_RECT_SOURCES",
    "WebHostIMECandidateRect",
    "WebHostIMEDispatchResult",
    "WebHostIMEPort",
    "WebHostIMEProbeResult",
    "commit_web_host_ime_text",
    "dispatch_web_host_ime_command",
    "refresh_web_host_ime_candidate_rect",
    "set_web_host_ime_composition",
]
