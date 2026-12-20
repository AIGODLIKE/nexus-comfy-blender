"""Private helper frame-publication notice."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class HelperFrameReady:
    """Latest published frame sequence for one helper surface."""

    frame_sequence: int
    helper_epoch: int


__all__ = ["HelperFrameReady"]
