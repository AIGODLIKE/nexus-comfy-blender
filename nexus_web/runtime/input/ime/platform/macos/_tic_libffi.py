"""Shared libffi closure helpers for macOS NSTextInputClient registrars."""

from __future__ import annotations

import ctypes
from dataclasses import dataclass

from ......contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from .._type_aliases import CtypesCallback, CtypesValue, NativeKeepalive, PointerCoercible
from ._tic_objc_values import _FFI_CIF_BUF_SIZE
from ._tic_runtime import retain_ffi_objects
from .platform_api import sel


@dataclass(frozen=True, slots=True)
class FfiClosureBundle:
    libffi: ctypes.CDLL
    closure_ptr: ctypes.c_void_p
    codeloc: ctypes.c_void_p
    closure_fn: CtypesCallback
    cif: ctypes.Array[ctypes.c_char]


def free_ffi_closure(libffi: ctypes.CDLL, closure_ptr: PointerCoercible | None) -> None:
    if not closure_ptr:
        return
    try:
        libffi.ffi_closure_free.argtypes = [ctypes.c_void_p]
        libffi.ffi_closure_free.restype = None
        libffi.ffi_closure_free(closure_ptr)
    except RECOVERABLE_EXCEPTIONS as exc:
        ignore_exception(
            "TextInputClient",
            exc,
            "libffi closure cleanup failed",
            throttle_key="tic:libffi_cleanup",
        )


def prepare_ffi_closure(
    *,
    libffi: ctypes.CDLL,
    ffi_abi: int,
    arg_count: int,
    result_type: CtypesValue,
    arg_types: CtypesValue,
    closure_fn: CtypesCallback,
) -> FfiClosureBundle:
    libffi.ffi_prep_cif.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    libffi.ffi_prep_cif.restype = ctypes.c_int
    cif = ctypes.create_string_buffer(_FFI_CIF_BUF_SIZE)
    status = libffi.ffi_prep_cif(
        cif,
        ffi_abi,
        arg_count,
        ctypes.byref(result_type),
        arg_types,
    )
    if status != 0:
        raise RuntimeError(f"ffi_prep_cif returned {status}")

    libffi.ffi_closure_alloc.argtypes = [ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
    libffi.ffi_closure_alloc.restype = ctypes.c_void_p
    codeloc = ctypes.c_void_p(0)
    raw_closure_ptr = libffi.ffi_closure_alloc(_FFI_CIF_BUF_SIZE, ctypes.byref(codeloc))
    closure_ptr = ctypes.c_void_p(int(raw_closure_ptr or 0))
    if not closure_ptr.value or not codeloc.value:
        raise RuntimeError("ffi_closure_alloc failed")

    libffi.ffi_prep_closure_loc.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    libffi.ffi_prep_closure_loc.restype = ctypes.c_int
    status = libffi.ffi_prep_closure_loc(
        closure_ptr,
        cif,
        closure_fn,
        None,
        codeloc,
    )
    if status != 0:
        free_ffi_closure(libffi, closure_ptr)
        raise RuntimeError(f"ffi_prep_closure_loc returned {status}")
    return FfiClosureBundle(
        libffi=libffi,
        closure_ptr=closure_ptr,
        codeloc=codeloc,
        closure_fn=closure_fn,
        cif=cif,
    )


def install_ffi_closure_method(
    rt: ctypes.CDLL,
    new_cls: int,
    *,
    selector_name: bytes | str,
    bundle: FfiClosureBundle,
    encoding: bytes,
) -> None:
    selector = sel(selector_name)
    added = bool(
        rt.class_addMethod(
            new_cls,
            selector,
            ctypes.c_void_p(bundle.codeloc.value),
            encoding,
        )
    )
    if added:
        return
    rt.class_replaceMethod.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_char_p,
    ]
    rt.class_replaceMethod.restype = ctypes.c_void_p
    rt.class_replaceMethod(
        new_cls,
        selector,
        ctypes.c_void_p(bundle.codeloc.value),
        encoding,
    )


def retain_ffi_closure_objects(bundle: FfiClosureBundle, extra: list[NativeKeepalive]) -> None:
    retain_ffi_objects(
        [
            bundle.libffi,
            bundle.closure_ptr,
            bundle.codeloc,
            bundle.closure_fn,
            bundle.cif,
            *extra,
        ]
    )


__all__ = [
    "FfiClosureBundle",
    "free_ffi_closure",
    "install_ffi_closure_method",
    "prepare_ffi_closure",
    "retain_ffi_closure_objects",
]
