"""Per-helper process lifecycle timeouts, ACK waits, and restart budget."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class HelperLifecyclePolicy:
    """Small policy object for one helper process lifecycle."""

    ready_timeout_seconds: float = 1.0
    control_ack_timeout_seconds: float = 1.5
    # reset_surfaces tears down every browser instance at once, so it needs a
    # much longer ack window than a single surface op -- worst case is first file-load.
    reset_ack_timeout_seconds: float = 5.0
    shutdown_timeout_seconds: float = 2.0
    # one restart absorbs a one-off crash; a second covers a rare driver reset.
    # anything past that is just papering over a boot loop.
    max_restart_attempts: int = 2
    # once a relaunched helper has stayed RUNNING this long, the prior crash is
    # treated as a settled one-off and the restart budget is refilled. Without a
    # reset, restart_count would count crashes over the whole process lifetime
    # instead of a recent burst, latching the helper into RESTART_LIMITED after
    # two unrelated crashes that may be hours apart.
    restart_count_reset_after_seconds: float = 60.0
    # One targeted, asynchronous close retry follows a missing/failed ACK.
    # A same-process "surface not found" reply proves that OnBeforeClose has
    # already removed the surface even when the original success ACK was lost.
    max_surface_close_retries: int = 1


__all__ = ["HelperLifecyclePolicy"]
