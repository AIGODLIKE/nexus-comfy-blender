"""Blender backend driver state helpers."""

from __future__ import annotations

import threading
from collections.abc import Callable, MutableMapping
from typing import TypeVar, cast

from . import environment

_T = TypeVar("_T")

DRIVER_NAMESPACE_UNAVAILABLE_MESSAGE = "Nexus Web Blender driver namespace is unavailable."

_driver_namespace_lock = threading.RLock()


def driver_namespace() -> MutableMapping[str, object]:
    """Return Blender's process-wide driver namespace for Web-owned slots."""

    module = environment.require_bpy_module()
    app = getattr(module, "app", None)
    namespace = getattr(app, "driver_namespace", None)
    if not isinstance(namespace, MutableMapping):
        raise RuntimeError(DRIVER_NAMESPACE_UNAVAILABLE_MESSAGE)
    return cast(MutableMapping[str, object], namespace)


def update_driver_namespace(callback: Callable[[MutableMapping[str, object]], _T]) -> _T:
    """Run a small mutation while holding the backend driver namespace lock."""

    with _driver_namespace_lock:
        return callback(driver_namespace())
