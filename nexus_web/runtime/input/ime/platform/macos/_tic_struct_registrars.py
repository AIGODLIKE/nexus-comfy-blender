"""Struct-return NSTextInputClient registrars backed by libffi closures."""

from __future__ import annotations

import ctypes
from collections.abc import Callable

from ......contracts.errors import RECOVERABLE_EXCEPTIONS, ignore_exception
from .._type_aliases import CtypesCallback
from ._tic_libffi import (
    FfiClosureBundle,
    free_ffi_closure,
    install_ffi_closure_method,
    prepare_ffi_closure,
    retain_ffi_closure_objects,
)
from ._tic_objc_values import (
    _NSRANGE_BYTES,
    _copy_first_rect_result,
    _load_libffi_env,
)
from .platform_api import NSRange


def _nsrange_closure_callback(
    get_range: Callable[[], tuple[int, int]],
) -> CtypesCallback:
    ClosureFn = ctypes.CFUNCTYPE(
        None,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    )

    def callback(
        _cif_p: ctypes.c_void_p,
        ret_p: ctypes.c_void_p,
        _args_p: ctypes.c_void_p,
        _user_p: ctypes.c_void_p,
    ) -> None:
        loc, length = get_range()
        range_buf = NSRange(location=ctypes.c_ulong(loc), length=ctypes.c_ulong(length))
        ctypes.memmove(ret_p, ctypes.byref(range_buf), _NSRANGE_BYTES)

    return ClosureFn(callback)


def _first_rect_closure_callback() -> CtypesCallback:
    ClosureFn = ctypes.CFUNCTYPE(
        None,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_void_p,
    )

    def callback(
        _cif_p: ctypes.c_void_p,
        ret_p: ctypes.c_void_p,
        args_p: ctypes.c_void_p,
        _user_p: ctypes.c_void_p,
    ) -> None:
        _copy_first_rect_result(ret_p=ret_p, args_p=args_p)

    return ClosureFn(callback)


def _register_nsrange_closure(
    rt: ctypes.CDLL,
    new_cls: int,
    selector_name: bytes,
    get_range: Callable[[], tuple[int, int]],
) -> None:
    # markedRange / selectedRange return NSRange ({uint64, uint64}); both ARM64
    # HFA and x86_64 stret require libffi because ctypes CFUNCTYPE cannot install
    # a reliable struct-return IMP for this selector family.
    libffi: ctypes.CDLL | None = None
    bundle: FfiClosureBundle | None = None
    installed = False
    try:
        libffi, FfiType, ffi_abi = _load_libffi_env("ime.macos.libffi")
        ffi_type_struct = 13

        ffi_ulong = FfiType.in_dll(libffi, "ffi_type_uint64")
        ffi_pointer = FfiType.in_dll(libffi, "ffi_type_pointer")

        nsrange_elems = (ctypes.POINTER(FfiType) * 3)(
            ctypes.pointer(ffi_ulong),
            ctypes.pointer(ffi_ulong),
            ctypes.cast(ctypes.c_void_p(0), ctypes.POINTER(FfiType)),
        )
        nsrange_ft = FfiType(size=0, alignment=0, type=ffi_type_struct, elements=nsrange_elems)

        atypes = (ctypes.POINTER(FfiType) * 2)(
            ctypes.pointer(ffi_pointer),
            ctypes.pointer(ffi_pointer),
        )

        closure_fn = _nsrange_closure_callback(get_range)
        bundle = prepare_ffi_closure(
            libffi=libffi,
            ffi_abi=ffi_abi,
            arg_count=2,
            result_type=nsrange_ft,
            arg_types=atypes,
            closure_fn=closure_fn,
        )
        install_ffi_closure_method(
            rt,
            new_cls,
            selector_name=selector_name,
            bundle=bundle,
            encoding=b"{_NSRange=QQ}16@0:8",
        )
        installed = True
        retain_ffi_closure_objects(
            bundle,
            [
                nsrange_ft,
                atypes,
                nsrange_elems,
            ],
        )
    except RECOVERABLE_EXCEPTIONS as exc:
        if not installed and libffi is not None:
            free_ffi_closure(libffi, None if bundle is None else bundle.closure_ptr)
        ignore_exception(
            "TextInputClient",
            exc,
            f"libffi nsrange imp failed for {selector_name!r}",
            throttle_key="tic:libffi_nsrange",
        )


def _register_first_rect_closure(rt: ctypes.CDLL, new_cls: int) -> None:
    # The superclass already has firstRectForCharacterRange:actualRange:;
    # forwardInvocation: cannot intercept inherited methods, so install a direct
    # overriding IMP with libffi for the CGRect struct-return ABI.
    libffi: ctypes.CDLL | None = None
    bundle: FfiClosureBundle | None = None
    installed = False
    try:
        libffi, FfiType, ffi_abi = _load_libffi_env("ime.macos.libffi")
        ffi_type_struct = 13

        ffi_double = FfiType.in_dll(libffi, "ffi_type_double")
        ffi_pointer = FfiType.in_dll(libffi, "ffi_type_pointer")
        ffi_ulong = FfiType.in_dll(libffi, "ffi_type_uint64")

        nsrange_elems = (ctypes.POINTER(FfiType) * 3)(
            ctypes.pointer(ffi_ulong),
            ctypes.pointer(ffi_ulong),
            ctypes.cast(ctypes.c_void_p(0), ctypes.POINTER(FfiType)),
        )
        nsrange_ft = FfiType(size=0, alignment=0, type=ffi_type_struct, elements=nsrange_elems)

        cgpoint_elems = (ctypes.POINTER(FfiType) * 3)(
            ctypes.pointer(ffi_double),
            ctypes.pointer(ffi_double),
            ctypes.cast(ctypes.c_void_p(0), ctypes.POINTER(FfiType)),
        )
        cgpoint_ft = FfiType(size=0, alignment=0, type=ffi_type_struct, elements=cgpoint_elems)

        cgsize_elems = (ctypes.POINTER(FfiType) * 3)(
            ctypes.pointer(ffi_double),
            ctypes.pointer(ffi_double),
            ctypes.cast(ctypes.c_void_p(0), ctypes.POINTER(FfiType)),
        )
        cgsize_ft = FfiType(size=0, alignment=0, type=ffi_type_struct, elements=cgsize_elems)

        cgrect_elems = (ctypes.POINTER(FfiType) * 3)(
            ctypes.pointer(cgpoint_ft),
            ctypes.pointer(cgsize_ft),
            ctypes.cast(ctypes.c_void_p(0), ctypes.POINTER(FfiType)),
        )
        cgrect_ft = FfiType(size=0, alignment=0, type=ffi_type_struct, elements=cgrect_elems)

        atypes = (ctypes.POINTER(FfiType) * 4)(
            ctypes.pointer(ffi_pointer),
            ctypes.pointer(ffi_pointer),
            ctypes.pointer(nsrange_ft),
            ctypes.pointer(ffi_pointer),
        )

        closure_fn = _first_rect_closure_callback()
        bundle = prepare_ffi_closure(
            libffi=libffi,
            ffi_abi=ffi_abi,
            arg_count=4,
            result_type=cgrect_ft,
            arg_types=atypes,
            closure_fn=closure_fn,
        )
        install_ffi_closure_method(
            rt,
            new_cls,
            selector_name="firstRectForCharacterRange:actualRange:",
            bundle=bundle,
            encoding=b"{CGRect={CGPoint=dd}{CGSize=dd}}40@0:8{_NSRange=QQ}16^{_NSRange=QQ}32",
        )
        installed = True
        retain_ffi_closure_objects(
            bundle,
            [
                cgrect_ft,
                cgpoint_ft,
                cgsize_ft,
                nsrange_ft,
                atypes,
                cgrect_elems,
                cgpoint_elems,
                cgsize_elems,
                nsrange_elems,
            ],
        )
    except RECOVERABLE_EXCEPTIONS as exc:
        if not installed and libffi is not None:
            free_ffi_closure(libffi, None if bundle is None else bundle.closure_ptr)
        ignore_exception("TextInputClient", exc, "libffi imp failed", throttle_key="tic:libffi_imp")


__all__ = [
    "_register_first_rect_closure",
    "_register_nsrange_closure",
]
