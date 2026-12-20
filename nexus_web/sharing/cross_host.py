"""Blender/Core coordination storage outside the neutral process anchor."""

from __future__ import annotations

from ..backend import driver_namespace


def get_cross_host_value(key: str) -> object | None:
    """Return a value from the separate Blender/Core coordination protocol."""

    return driver_namespace().get(key)


def set_cross_host_value(key: str, value: object) -> None:
    """Store a value in the separate Blender/Core coordination protocol."""

    driver_namespace()[key] = value


__all__ = ["get_cross_host_value", "set_cross_host_value"]
