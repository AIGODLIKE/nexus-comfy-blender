"""Single-source host platform predicates and basic capabilities.

These wrap ``sys.platform`` so the rest of the package never open-codes the
comparison in two different styles (``== "win32"`` vs ``.startswith("win")``).
``sys.platform`` is always ``"win32"`` on Windows and ``"darwin"`` on macOS, so
strict equality is the canonical form.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from typing import cast


def current_posix_user_id() -> int | None:
    """Return the current POSIX user id when the host exposes one."""

    getuid_candidate: object = getattr(os, "getuid", None)
    if not callable(getuid_candidate):
        return None
    getuid = cast(Callable[[], int], getuid_candidate)
    return getuid()


def is_macos() -> bool:
    """Return whether the current host is macOS."""

    return sys.platform == "darwin"


def is_windows() -> bool:
    """Return whether the current host is Windows."""

    return sys.platform == "win32"


def is_posix() -> bool:
    """Return whether the current host exposes the POSIX process/signal model.

    This is the capability axis (``os.name``), orthogonal to the OS-identity
    predicates above: it gates FIFO, process-group and signal code paths that
    exist on macOS but not Windows, without asserting a specific OS. Keep
    Windows-only ``ctypes``/handle branches on a direct ``os.name``/
    ``sys.platform`` comparison instead, so the type checker still skips them
    on non-Windows hosts.
    """

    return os.name == "posix"


__all__ = ["current_posix_user_id", "is_macos", "is_posix", "is_windows"]
