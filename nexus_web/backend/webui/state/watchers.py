"""Blender dirty watchers for builtin WebUI state providers."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Protocol, cast

from ....contracts.json import JSONValue
from ...environment import load_bpy_module, require_bpy_module
from ...registry import append_app_handler, is_timer_registered, register_timer, remove_app_handler, unregister_timer
from .context import BlenderStateFingerprint, BlenderStatePollTarget

_WATCH_INTERVAL_SECONDS = 0.1
_IDLE_WATCH_INTERVAL_SECONDS = 1.0

_dirty_callback: Callable[[tuple[str, ...]], None] | None = None
_should_poll_callback: Callable[[], bool] | None = None
_dirty_fingerprints: (
    Callable[[object, tuple[BlenderStatePollTarget, ...]], tuple[BlenderStateFingerprint, ...]] | None
) = None
_poll_targets_callback: Callable[[], tuple[BlenderStatePollTarget, ...]] | None = None
_state_keys: tuple[str, ...] = ()
_depsgraph_state_keys: tuple[str, ...] = ()
_depsgraph_handler: Callable[..., None] | None = None
_load_post_handler: Callable[..., None] | None = None
_timer_installed = False
_last_fingerprints: dict[str, tuple[JSONValue, ...]] = {}
_OBJECT_TRANSFORM_STATE_KEYS = frozenset({"blender.activeObject", "blender.object"})


class _DepsgraphLike(Protocol):
    updates: Iterable[object]


class _DepsgraphUpdateLike(Protocol):
    id: object
    is_updated_transform: object
    is_updated_geometry: object
    is_updated_shading: object


class _BlenderDataBlockLike(Protocol):
    bl_rna: object


class _BlenderRnaLike(Protocol):
    identifier: object


def install_blender_webui_state_watchers(
    mark_dirty: Callable[[tuple[str, ...]], None],
    *,
    dirty_fingerprints: Callable[[object, tuple[BlenderStatePollTarget, ...]], tuple[BlenderStateFingerprint, ...]],
    depsgraph_state_keys: tuple[str, ...],
    state_keys: tuple[str, ...],
    poll_targets: Callable[[], tuple[BlenderStatePollTarget, ...]] | None = None,
    should_poll: Callable[[], bool] | None = None,
) -> bool:
    """Install lightweight Blender dirty markers for builtin WebUI states."""

    global _depsgraph_handler, _depsgraph_state_keys, _dirty_callback, _dirty_fingerprints, _last_fingerprints
    global _load_post_handler
    global _poll_targets_callback
    global _should_poll_callback, _state_keys, _timer_installed
    if load_bpy_module() is None:
        return False
    _dirty_callback = mark_dirty
    _dirty_fingerprints = dirty_fingerprints
    _poll_targets_callback = poll_targets
    _should_poll_callback = should_poll
    _depsgraph_state_keys = depsgraph_state_keys
    _state_keys = state_keys
    _last_fingerprints = {}
    if _depsgraph_handler is None:
        _depsgraph_handler = append_app_handler("depsgraph_update_post", _on_blender_depsgraph_dirty, persistent=True)
        if _depsgraph_handler is None:
            raise RuntimeError("Blender depsgraph state watcher is unavailable.")
    if _load_post_handler is None:
        _load_post_handler = append_app_handler("load_post", _on_blender_load_dirty, persistent=True)
        if _load_post_handler is None:
            raise RuntimeError("Blender load state watcher is unavailable.")
    if not _timer_installed:
        register_timer(_poll_blender_state_dirty, first_interval=_WATCH_INTERVAL_SECONDS, persistent=True)
        _timer_installed = True
    _mark_all_blender_states_dirty()
    return _dirty_callback is not None


def uninstall_blender_webui_state_watchers() -> None:
    """Remove builtin Blender dirty markers."""

    global _depsgraph_handler, _depsgraph_state_keys, _dirty_callback, _dirty_fingerprints, _last_fingerprints
    global _load_post_handler
    global _poll_targets_callback
    global _should_poll_callback, _state_keys, _timer_installed
    errors: list[RuntimeError] = []
    if _depsgraph_handler is not None:
        try:
            remove_app_handler("depsgraph_update_post", _depsgraph_handler)
        except RuntimeError as exc:
            errors.append(exc)
        else:
            _depsgraph_handler = None
    if _load_post_handler is not None:
        try:
            remove_app_handler("load_post", _load_post_handler)
        except RuntimeError as exc:
            errors.append(exc)
        else:
            _load_post_handler = None
    if _timer_installed:
        try:
            if is_timer_registered(_poll_blender_state_dirty):
                unregister_timer(_poll_blender_state_dirty)
        except RuntimeError as exc:
            errors.append(exc)
        else:
            _timer_installed = False
    if errors:
        for cleanup_error in errors[1:]:
            errors[0].add_note(f"Additional Blender state watcher cleanup failed: {cleanup_error}")
        raise errors[0]
    _dirty_callback = None
    _dirty_fingerprints = None
    _poll_targets_callback = None
    _should_poll_callback = None
    _depsgraph_state_keys = ()
    _state_keys = ()
    _last_fingerprints = {}


def _on_blender_depsgraph_dirty(_scene: object | None = None, depsgraph: object | None = None) -> None:
    _mark_blender_states_dirty(_depsgraph_dirty_state_keys(depsgraph))


def _on_blender_load_dirty(*_args: object) -> None:
    _mark_all_blender_states_dirty()


def _poll_blender_state_dirty() -> float:
    global _last_fingerprints
    if _should_poll_callback is not None and not _should_poll_callback():
        _last_fingerprints = {}
        return _IDLE_WATCH_INTERVAL_SECONDS
    if _dirty_fingerprints is None:
        return _WATCH_INTERVAL_SECONDS
    try:
        targets = _poll_targets_callback() if _poll_targets_callback is not None else ()
        fingerprints = _dirty_fingerprints(require_bpy_module(), targets)
    except RuntimeError:
        return _WATCH_INTERVAL_SECONDS
    changed_keys = _changed_state_keys(fingerprints)
    _last_fingerprints = {fingerprint.target_key: fingerprint.value for fingerprint in fingerprints}
    if not changed_keys:
        return _WATCH_INTERVAL_SECONDS
    _mark_blender_states_dirty(changed_keys)
    return _WATCH_INTERVAL_SECONDS


def _changed_state_keys(fingerprints: tuple[BlenderStateFingerprint, ...]) -> tuple[str, ...]:
    changed: list[str] = []
    for fingerprint in fingerprints:
        if _last_fingerprints.get(fingerprint.target_key) == fingerprint.value:
            continue
        if fingerprint.state_key not in changed:
            changed.append(fingerprint.state_key)
    return tuple(changed)


def _mark_all_blender_states_dirty() -> None:
    _mark_blender_states_dirty(_state_keys)


def _mark_blender_states_dirty(keys: tuple[str, ...]) -> None:
    if _dirty_callback is not None:
        _dirty_callback(keys)


def _depsgraph_dirty_state_keys(depsgraph: object | None) -> tuple[str, ...]:
    if depsgraph is None:
        return _depsgraph_state_keys
    try:
        updates = tuple(cast(_DepsgraphLike, depsgraph).updates)
    except (AttributeError, TypeError, RuntimeError):
        return _depsgraph_state_keys
    if not updates:
        return _depsgraph_state_keys
    if all(_is_object_transform_update(update) for update in updates):
        return tuple(key for key in _depsgraph_state_keys if key in _OBJECT_TRANSFORM_STATE_KEYS)
    return _depsgraph_state_keys


def _is_object_transform_update(update: object) -> bool:
    try:
        typed_update = cast(_DepsgraphUpdateLike, update)
        data_block = typed_update.id
        is_transform = typed_update.is_updated_transform
        is_geometry = typed_update.is_updated_geometry
    except (AttributeError, RuntimeError):
        return False
    if not _is_blender_object_data_block(data_block):
        return False
    if is_transform is not True:
        return False
    if is_geometry is True:
        return False
    try:
        is_shading = typed_update.is_updated_shading
    except (AttributeError, RuntimeError):
        is_shading = False
    return is_shading is not True


def _is_blender_object_data_block(data_block: object) -> bool:
    try:
        bl_rna = cast(_BlenderDataBlockLike, data_block).bl_rna
        identifier = cast(_BlenderRnaLike, bl_rna).identifier
    except AttributeError:
        identifier = None
    if identifier == "Object":
        return True
    return type(data_block).__name__ == "Object"


__all__ = [
    "install_blender_webui_state_watchers",
    "uninstall_blender_webui_state_watchers",
]
