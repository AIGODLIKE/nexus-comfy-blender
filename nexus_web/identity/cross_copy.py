"""Cross-copy-safe class identity helpers for Nexus UI Web."""

from __future__ import annotations

from typing import TypeGuard, TypeVar

_T = TypeVar("_T")


def _canonical_module_suffix(module: str) -> str:
    if ".nexus_web." in module:
        return module.rsplit(".nexus_web.", 1)[-1]
    if module.startswith("nexus_web."):
        return module[len("nexus_web.") :]
    return module


def class_shapes_match(actual_cls: type[object], expected_cls: type[object]) -> bool:
    """Return whether two class objects represent the same Nexus Web class."""

    if actual_cls is expected_cls:
        return True
    if actual_cls.__name__ != expected_cls.__name__:
        return False
    actual_module = actual_cls.__module__
    expected_module = expected_cls.__module__
    if actual_module == expected_module:
        return True
    return _canonical_module_suffix(actual_module) == _canonical_module_suffix(expected_module)


def is_cross_copy_instance(value: object, expected_cls: type[_T]) -> TypeGuard[_T]:
    """Return whether ``value`` is an instance of ``expected_cls`` across copies."""

    actual_class = value.__class__
    for base in actual_class.__mro__:
        if class_shapes_match(base, expected_cls):
            return True
    return False


__all__ = ["class_shapes_match", "is_cross_copy_instance"]
