"""Main-thread confinement invariant for Web-owned mutable state."""

from __future__ import annotations

import threading


class WebThreadAffinityError(RuntimeError):
    """Raised when main-thread-confined Web state is touched off-thread."""

    component: str
    operation: str

    def __init__(self, component: str, operation: str, thread_name: str) -> None:
        super().__init__(
            f"{component}.{operation} must run on Blender's main thread, but was called from thread {thread_name!r}."
        )
        self.component = component
        self.operation = operation


def is_main_thread() -> bool:
    """Return whether the caller runs on the process main thread."""

    return threading.current_thread() is threading.main_thread()


def assert_main_thread(component: str, operation: str) -> None:
    """Enforce that main-thread-confined Web state is touched on the main thread."""

    if is_main_thread():
        return
    raise WebThreadAffinityError(component, operation, threading.current_thread().name)


__all__ = ["WebThreadAffinityError", "assert_main_thread", "is_main_thread"]
