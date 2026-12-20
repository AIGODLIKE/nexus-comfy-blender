"""Blender backend registry helpers."""

from __future__ import annotations

from collections.abc import Callable
from types import ModuleType
from typing import cast

from . import environment


def _timers(module: ModuleType) -> object:
    app = getattr(module, "app", None)
    timers = getattr(app, "timers", None)
    if timers is None:
        raise RuntimeError("Blender app timers are unavailable.")
    return timers


def register_timer(
    callback: Callable[[], float | None],
    *,
    first_interval: float = 0.0,
    persistent: bool = False,
) -> object:
    """Register a Blender timer behind the Web backend boundary."""

    register = getattr(_timers(environment.require_bpy_module()), "register", None)
    if not callable(register):
        raise RuntimeError("Blender timer register is unavailable.")
    return register(callback, first_interval=first_interval, persistent=persistent)


def unregister_timer(callback: Callable[[], float | None]) -> None:
    """Unregister a Blender timer behind the Web backend boundary."""

    unregister = getattr(_timers(environment.require_bpy_module()), "unregister", None)
    if not callable(unregister):
        raise RuntimeError("Blender timer unregister is unavailable.")
    unregister(callback)


def append_app_handler(
    handler_name: str,
    callback: Callable[..., None],
    *,
    persistent: bool = False,
) -> Callable[..., None] | None:
    """Append a Blender app handler and return the installed callback."""

    module = environment.load_bpy_module()
    if module is None:
        return None
    handlers = getattr(getattr(module, "app", None), "handlers", None)
    collection = getattr(handlers, str(handler_name), None)
    append_handler = getattr(collection, "append", None)
    if not callable(append_handler):
        return None
    installed = callback
    persistent_factory = getattr(handlers, "persistent", None)
    if persistent and callable(persistent_factory):
        installed = cast(Callable[..., None], persistent_factory(callback))
    append_handler(installed)
    return installed


def remove_app_handler(handler_name: str, callback: Callable[..., None]) -> None:
    """Remove a Blender app handler if it is currently installed."""

    module = environment.load_bpy_module()
    if module is None:
        raise RuntimeError("Blender is unavailable while an app handler remains installed.")
    handlers = getattr(getattr(module, "app", None), "handlers", None)
    collection = getattr(handlers, str(handler_name), None)
    remove_handler = getattr(collection, "remove", None)
    if not callable(remove_handler):
        raise RuntimeError(f"Blender app handler removal is unavailable: {handler_name}.")
    try:
        remove_handler(callback)
    except ValueError:
        return


def is_timer_registered(callback: Callable[[], float | None]) -> bool:
    """Return whether a Blender timer is registered."""

    is_registered = getattr(_timers(environment.require_bpy_module()), "is_registered", None)
    if not callable(is_registered):
        return False
    return bool(is_registered(callback))


def register_blender_class(cls: type[object]) -> None:
    """Register a Blender class through the Web backend boundary."""

    utils = getattr(environment.require_bpy_module(), "utils", None)
    register_class = getattr(utils, "register_class", None)
    if not callable(register_class):
        raise RuntimeError("Blender class registration is unavailable.")
    register_class(cls)


def is_blender_class_registered(cls: type[object]) -> bool:
    """Return whether Blender still owns the exact class object."""

    utils = getattr(environment.require_bpy_module(), "utils", None)
    is_registered_class = getattr(utils, "is_registered_class", None)
    if callable(is_registered_class):
        return bool(is_registered_class(cls))
    is_registered = getattr(cls, "is_registered", None)
    if isinstance(is_registered, bool):
        return is_registered
    raise RuntimeError("Blender class registration query is unavailable.")


def unregister_blender_class(cls: type[object]) -> None:
    """Unregister a Blender class through the Web backend boundary."""

    utils = getattr(environment.require_bpy_module(), "utils", None)
    unregister_class = getattr(utils, "unregister_class", None)
    if not callable(unregister_class):
        raise RuntimeError("Blender class unregistration is unavailable.")
    unregister_class(cls)
