"""Blender view NSTextInputClient protocol injection."""

from __future__ import annotations

import ctypes

from ......contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception, report_exception
from ._objc_runtime import msg0, msg0_void
from .platform_api import IS_MACOS, require_objc
from .session_state import MacOSIMESessionState, activate_session, clear_active_session, get_active_session
from .text_input_client import get_or_create_tic_subclass


def _reactivate_input_context(view_ptr: int) -> None:
    # Switching a view's ISA does not re-arm its NSTextInputContext; toggle it so
    # the system rebinds the input client to the freshly patched view. Run
    # synchronously: the Web binding never supplies a frame-scheduling pair, and
    # real-machine validation confirmed the immediate toggle is sufficient.
    if view_ptr <= 0:
        return
    view = ctypes.c_void_p(view_ptr)
    try:
        ctx = msg0(view, "inputContext")
        if ctx:
            msg0_void(ctx, "deactivate")
            msg0_void(ctx, "activate")
    except RECOVERABLE_EXCEPTIONS as e:
        ignore_exception("ViewPatcher", e, "reactivate input context failed", throttle_key="ViewPatcher:reactivate")


def _restore_original_class(rt: ctypes.CDLL, session: MacOSIMESessionState) -> None:
    rt.object_setClass(ctypes.c_void_p(session.view_ptr), session.original_class_ptr)


def _replace_active_session(session: MacOSIMESessionState, active_session: MacOSIMESessionState) -> bool:
    session.original_class_ptr = active_session.original_class_ptr
    clear_active_session(expected_session=active_session)
    activate_session(session)
    _reactivate_input_context(session.view_ptr)
    return True


def _rollback_patched_view(rt: ctypes.CDLL, session: MacOSIMESessionState) -> None:
    try:
        _restore_original_class(rt, session)
    except RECOVERABLE_EXCEPTIONS as rollback_exc:
        report_exception(
            "ViewPatcher",
            rollback_exc,
            "NSTextInputClient install rollback failed",
            severity="ignorable",
            capture_stack=False,
            throttle_key="ViewPatcher:install:rollback",
        )


def _install_new_view(
    rt: ctypes.CDLL,
    session: MacOSIMESessionState,
    previous_session: MacOSIMESessionState | None,
) -> bool:
    session.original_class_ptr = int(rt.object_getClass(ctypes.c_void_p(session.view_ptr)) or 0)
    if not session.original_class_ptr:
        return False
    nexus_class = get_or_create_tic_subclass(session.original_class_ptr)
    if not nexus_class:
        return False
    patched_new_view = False
    try:
        # Patch the new view first so a failed switch cannot leave both views unpatched.
        rt.object_setClass(ctypes.c_void_p(session.view_ptr), nexus_class)
        patched_new_view = True
        if previous_session is not None:
            _restore_original_class(rt, previous_session)
        activate_session(session)
        _reactivate_input_context(session.view_ptr)
        return True
    except RECOVERABLE_EXCEPTIONS:
        if patched_new_view:
            _rollback_patched_view(rt, session)
        raise


def install(session: MacOSIMESessionState) -> bool:
    """Install or switch to a new IME session on the target view."""
    if not IS_MACOS:
        return False
    try:
        if not session.ns_window_ptr or not session.view_ptr:
            return False
        rt = require_objc()
        active_session = get_active_session()
        if active_session is not None and active_session.view_ptr == session.view_ptr:
            return _replace_active_session(session, active_session)
        if active_session is not None and not active_session.original_class_ptr:
            return False
        return _install_new_view(rt, session, active_session)
    except RECOVERABLE_EXCEPTIONS as e:
        clear_active_session(expected_session=session)
        report_exception(
            "ViewPatcher",
            e,
            "NSTextInputClient install failed",
            severity="ignorable",
            capture_stack=False,
            throttle_key="ViewPatcher:install",
        )
        return False


def uninstall(session: MacOSIMESessionState | None = None) -> None:
    """Uninstall the active session's NSTextInputClient injection and restore the original ISA."""
    if not IS_MACOS:
        return
    active_session = get_active_session()
    if session is None:
        target_session = active_session
    elif active_session is session:
        target_session = session
    else:
        return
    if target_session is None:
        return
    try:
        if not target_session.view_ptr or not target_session.original_class_ptr:
            clear_active_session(expected_session=target_session)
            return
        rt = require_objc()
        _restore_original_class(rt, target_session)
        clear_active_session(expected_session=target_session)
    except RECOVERABLE_EXCEPTIONS as e:
        report_exception(
            "ViewPatcher",
            e,
            "NSTextInputClient uninstall failed",
            severity="ignorable",
            capture_stack=False,
            throttle_key="ViewPatcher:uninstall",
        )


__all__ = ["install", "uninstall"]
