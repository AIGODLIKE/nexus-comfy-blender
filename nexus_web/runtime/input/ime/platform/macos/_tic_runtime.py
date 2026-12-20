"""Shared runtime state, keepalive write primitives, gated diagnostics and active-session
accessors for the NSTextInputClient subclass injection."""

from __future__ import annotations

import ctypes
from typing import cast

from ......sharing import get_owner_capability, setdefault_process_infrastructure
from .._type_aliases import CtypesValue, HostHandle, NativeKeepalive, ObjcReturnValue, PointerCoercible
from ..common.callback_ports import CallbackPorts
from ..common.opaque_value_coercion import opaque_int_or_zero
from .session_state import (
    ACTIVE_SESSION_CAPABILITY_ABI,
    ACTIVE_SESSION_CAPABILITY_NAME,
    TEXT_INPUT_CLIENT_NAMESPACE,
    CompositionPhase,
    MacOSIMESessionState,
)

# Prevent ctypes CFUNCTYPE objects from being garbage-collected. The fixed
# process-infrastructure slot retains the first published trampoline identity;
# the trampoline resolves the committed owner capability on every call rather
# than capturing that copy's mutable session state.
#
# CROSS-COPY WIRE CONSTANT: TEXT_INPUT_CLIENT_NAMESPACE must stay literally
# "...macos.text_input_client" even though this code now lives in _tic_runtime.
# sharing.store keys identity by this string; renaming it to match this file's
# path would fork the keepalive list across already-running copies and dangle
# the ObjC IMP pointers this list exists to protect.
_imp_keepalive: list[NativeKeepalive] = cast(
    "list[NativeKeepalive]",
    setdefault_process_infrastructure(
        namespace=TEXT_INPUT_CLIENT_NAMESPACE,
        name="imp_keepalive",
        infrastructure_kind="macos.text_input_client.imp_keepalive",
        infrastructure_abi=1,
        factory=list,
    ),
)


# Cache created subclasses: original_class_ptr -> nexus_subclass_ptr
# (cross-copy shared so subclass injection is performed once per process).
_subclass_cache: dict[int, int] = cast(
    "dict[int, int]",
    setdefault_process_infrastructure(
        namespace=TEXT_INPUT_CLIENT_NAMESPACE,
        name="subclass_cache",
        infrastructure_kind="macos.text_input_client.subclass_cache",
        infrastructure_abi=1,
        factory=dict,
    ),
)


# NSUInteger max value, used for NSRange.location to indicate "no selection"
_NS_NOT_FOUND: int = 0x7FFFFFFFFFFFFFFF


# Keepalive write primitives — the single sink for every registrar's keepalive write.
# install_method is the collapsed tail of all 18 CFUNCTYPE registrars: it appends the
# wrapper BEFORE class_addMethod, stores the CFUNCTYPE wrapper (never a bare c_void_p),
# passes the encoding bytes verbatim, and sets no argtypes. retain_ffi_objects keeps the
# two libffi closure bundles alive. Both write the one shared _imp_keepalive list, so its
# single identity (and the GC safety that depends on it) is preserved.
def install_method(
    rt: ctypes.CDLL,
    new_cls: int,
    selector: CtypesValue,
    imp: ctypes._CData,
    encoding: bytes,
) -> None:
    _imp_keepalive.append(imp)
    rt.class_addMethod(new_cls, selector, ctypes.cast(imp, ctypes.c_void_p), encoding)


def retain_ffi_objects(objs: list[NativeKeepalive]) -> None:
    _imp_keepalive.extend(objs)


def keepalive_count() -> int:
    return len(_imp_keepalive)


def rollback_keepalive(index: int) -> None:
    del _imp_keepalive[max(0, int(index)) :]


def _active_session_or_none() -> MacOSIMESessionState | None:
    getter = get_owner_capability(
        namespace=TEXT_INPUT_CLIENT_NAMESPACE,
        name=ACTIVE_SESSION_CAPABILITY_NAME,
        capability_abi=ACTIVE_SESSION_CAPABILITY_ABI,
    )
    if getter is None:
        return None
    return cast("MacOSIMESessionState | None", getter())


def _active_callbacks() -> CallbackPorts | None:
    session = _active_session_or_none()
    if session is None:
        return None
    return session.callbacks


def _active_widget() -> HostHandle | None:
    session = _active_session_or_none()
    if session is None:
        return None
    return session.get_widget()


def _objc_pointer_value(value: ObjcReturnValue | PointerCoercible | None) -> int:
    return opaque_int_or_zero(value)


# Distinct signature kept on purpose: callers pass a non-optional ObjC scalar
# (e.g. a c_long return) here, so the type stays narrower than the pointer form
# while sharing the single coercion sink.
def _objc_int_value(value: ObjcReturnValue | PointerCoercible) -> int:
    return _objc_pointer_value(value)


def get_composition_phase() -> CompositionPhase:
    session = _active_session_or_none()
    if session is None:
        return CompositionPhase.IDLE
    return session.composition_phase


__all__ = [
    "_NS_NOT_FOUND",
    "_active_callbacks",
    "_active_session_or_none",
    "_active_widget",
    "_objc_int_value",
    "_objc_pointer_value",
    "_subclass_cache",
    "get_composition_phase",
    "install_method",
    "keepalive_count",
    "retain_ffi_objects",
    "rollback_keepalive",
]
