"""Windows CF_DIB -> PNG conversion via WIC (Windows Imaging Component).

Everything here is Windows-only and is reached lazily through the Windows
clipboard reader. Pure DIB parsing and shared global-memory bindings live in
separate sibling modules so this file owns only the WIC conversion pipeline.

This project does not depend on comtypes/pywin32, so every WIC interface is
called through its vtable by slot index, exactly like
``runtime/input/ime/platform/windows/tsf_com.py`` already does for TSF. Vtable
layouts below are transcribed from the published wincodec.h and are stable
across Windows versions; a wrong slot index is undefined behaviour rather than
a catchable error, so every call site names the interface/method/slot it
invokes and every HRESULT is checked immediately after the call.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import uuid
from _ctypes import CFuncPtr
from collections.abc import Callable
from typing import TYPE_CHECKING, Final, TypeAlias, cast

from ....contracts.dynlib import load_windll
from ....contracts.errors import ignore_exception
from .windows_dib import DibInfoHeader, build_bmp_file_bytes, parse_dib_info_header
from .windows_memory import load_kernel32, read_global_handle_bytes

_DYLIB_DOMAIN = "web.backend"
_GMEM_MOVEABLE: Final = 0x0002

if TYPE_CHECKING:
    _CtypesValue: TypeAlias = ctypes._CData
else:
    _CtypesValue: TypeAlias = object

_CtypesArgType: TypeAlias = type[_CtypesValue]


# ---------------------------------------------------------------------------
# WIC/COM constants, the GUID struct, and the ole32 loader.
# ---------------------------------------------------------------------------

_HRESULT = ctypes.c_long
_S_OK: Final = 0
_S_FALSE: Final = 1
# CoInitializeEx's "already initialized with a different concurrency model on
# this thread" HRESULT, expressed as ctypes.c_long would read it back (i.e.
# the correct signed 32-bit representation of 0x80010106).
_RPC_E_CHANGED_MODE: Final[int] = int(ctypes.c_long(0x80010106).value)

_CLSCTX_INPROC_SERVER: Final = 0x1
_COINIT_APARTMENTTHREADED: Final = 0x2

_WIC_DECODE_METADATA_CACHE_ON_DEMAND: Final = 0x1
_WIC_BITMAP_ENCODER_NO_CACHE: Final = 0x2
_WIC_BITMAP_DITHER_TYPE_NONE: Final = 0x0
_WIC_BITMAP_PALETTE_TYPE_CUSTOM: Final = 0x0

# Verify against wincodec.h / the Windows SDK if real-machine encoding fails;
# these are transcribed from memory, not compiled against the SDK.
_CLSID_WIC_IMAGING_FACTORY: Final = "cacaf262-9370-4615-a13b-9f5539da4c0a"
_IID_IWIC_IMAGING_FACTORY: Final = "ec5ec8a9-c395-4314-9c77-54d7a935ff70"
_GUID_CONTAINER_FORMAT_PNG: Final = "1b7cfaf4-713f-473c-bbcd-6137425faeaf"
_GUID_WIC_PIXEL_FORMAT_DONT_CARE: Final = "00000000-0000-0000-0000-000000000000"


class _GUID(ctypes.Structure):
    _fields_ = [
        ("data1", wintypes.DWORD),
        ("data2", wintypes.WORD),
        ("data3", wintypes.WORD),
        ("data4", ctypes.c_ubyte * 8),
    ]


def _guid(value: str) -> _GUID:
    parsed = uuid.UUID(value)
    data4 = (ctypes.c_ubyte * 8)(*parsed.bytes[8:])
    return _GUID(
        data1=parsed.time_low & 0xFFFFFFFF,
        data2=parsed.time_mid & 0xFFFF,
        data3=parsed.time_hi_version & 0xFFFF,
        data4=data4,
    )


def _load_ole32() -> ctypes.CDLL | None:
    ole32 = load_windll(
        "ole32",
        required=False,
        tag="backend.resource_clipboard.ole32",
        domain=_DYLIB_DOMAIN,
        on_ignored=_on_dylib_ignored,
    )
    if ole32 is None:
        return None
    try:
        ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        ole32.CoInitializeEx.restype = _HRESULT
        ole32.CoUninitialize.argtypes = []
        ole32.CoUninitialize.restype = None
        ole32.CoCreateInstance.argtypes = [
            ctypes.POINTER(_GUID),
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        ole32.CoCreateInstance.restype = _HRESULT
        ole32.CreateStreamOnHGlobal.argtypes = [wintypes.HGLOBAL, wintypes.BOOL, ctypes.POINTER(ctypes.c_void_p)]
        ole32.CreateStreamOnHGlobal.restype = _HRESULT
        ole32.GetHGlobalFromStream.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.HGLOBAL)]
        ole32.GetHGlobalFromStream.restype = _HRESULT
    except (AttributeError, OSError) as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to bind Windows clipboard ole32 APIs",
            throttle_key="NexusWebBackend:clipboard_resource_ole32",
        )
        return None
    return ole32


def _on_dylib_ignored(category: str, exc: BaseException, message: str) -> None:
    ignore_exception(category, exc, message, throttle_key="NexusWebBackend:clipboard_resource_windows:dylib")


# ---------------------------------------------------------------------------
# WIC vtable dispatch helpers.
# ---------------------------------------------------------------------------


def _invoke_hresult_method(
    pointer: int,
    index: int,
    argtypes: tuple[_CtypesArgType, ...],
    args: tuple[object, ...],
) -> int:
    """Call one HRESULT-returning COM vtable method by slot index.

    Every WIC interface used here derives from IUnknown, so slots 0-2 are
    always QueryInterface/AddRef/Release, and interface-specific methods
    start at slot 3 (or later for interfaces that also carry
    IWICBitmapSource's 5 methods). Keep this the single choke point for
    vtable dispatch; callers document the interface/method/slot per call.
    """

    handle = ctypes.c_void_p(pointer)
    vtable = ctypes.cast(handle, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    address = int(ctypes.cast(vtable[index], ctypes.c_void_p).value or 0)
    if address == 0:
        raise OSError(f"COM vtable slot {index} is unavailable")
    factory = cast("Callable[..., type[CFuncPtr]]", ctypes.CFUNCTYPE)
    prototype = factory(_HRESULT, ctypes.c_void_p, *argtypes)
    invoke = cast("Callable[[int], Callable[..., int]]", prototype)
    return int(invoke(address)(handle, *args))


def _check_hr(hr: int, step: str) -> None:
    if hr < 0:
        raise OSError(f"Windows clipboard bitmap conversion step '{step}' failed with hresult=0x{hr & 0xFFFFFFFF:08x}")


def _release(pointer: int) -> None:
    if not pointer:
        return
    try:
        # IUnknown::Release is a fixed vtable slot (2) on every COM interface.
        # It returns a ULONG refcount rather than an HRESULT, but the return
        # value is discarded here, so reusing the HRESULT-shaped invoker for
        # it is harmless.
        _invoke_hresult_method(pointer, 2, (), ())
    except OSError as exc:
        ignore_exception(
            "NexusWebBackend",
            exc,
            "failed to release a WIC/COM interface pointer",
            throttle_key="NexusWebBackend:clipboard_wic_release",
        )


def _com_initialize(ole32: ctypes.CDLL) -> bool:
    """Initialize COM on this thread; return whether we own a ref to release.

    RPC_E_CHANGED_MODE means COM is already initialized on this thread (for
    example by Blender itself) with a different concurrency model -- WIC can
    still be used through it, but we must not call CoUninitialize since we
    did not add a reference.
    """

    hr = int(ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED))
    if hr in (_S_OK, _S_FALSE):
        return True
    if hr == _RPC_E_CHANGED_MODE:
        return False
    raise OSError(f"CoInitializeEx failed with hresult=0x{hr & 0xFFFFFFFF:08x}")


def _create_wic_imaging_factory(ole32: ctypes.CDLL) -> int:
    clsid = _guid(_CLSID_WIC_IMAGING_FACTORY)
    iid = _guid(_IID_IWIC_IMAGING_FACTORY)
    factory_out = ctypes.c_void_p()
    hr = int(
        ole32.CoCreateInstance(
            ctypes.byref(clsid),
            None,
            _CLSCTX_INPROC_SERVER,
            ctypes.byref(iid),
            ctypes.byref(factory_out),
        )
    )
    _check_hr(hr, "CoCreateInstance(WICImagingFactory)")
    return int(factory_out.value or 0)


def _write_global_memory(kernel32: ctypes.CDLL, data: bytes) -> int:
    handle = int(kernel32.GlobalAlloc(_GMEM_MOVEABLE, ctypes.c_size_t(len(data))) or 0)
    if not handle:
        raise OSError("GlobalAlloc failed while staging clipboard DIB bytes")
    pointer = kernel32.GlobalLock(handle)
    if not pointer:
        kernel32.GlobalFree(handle)
        raise OSError("GlobalLock failed while staging clipboard DIB bytes")
    try:
        ctypes.memmove(pointer, data, len(data))
    finally:
        kernel32.GlobalUnlock(handle)
    return handle


def _create_stream_on_hglobal(ole32: ctypes.CDLL, hglobal: int, *, take_ownership: bool) -> int:
    stream_out = ctypes.c_void_p()
    hr = int(ole32.CreateStreamOnHGlobal(hglobal, take_ownership, ctypes.byref(stream_out)))
    _check_hr(hr, "CreateStreamOnHGlobal")
    return int(stream_out.value or 0)


def _read_stream_on_hglobal_bytes(ole32: ctypes.CDLL, kernel32: ctypes.CDLL, stream: int) -> bytes | None:
    hglobal_out = wintypes.HGLOBAL()
    hr = int(ole32.GetHGlobalFromStream(stream, ctypes.byref(hglobal_out)))
    _check_hr(hr, "GetHGlobalFromStream")
    handle = hglobal_out.value
    if not handle:
        return None
    return read_global_handle_bytes(kernel32, int(handle))


def _wic_create_decoder_from_stream(factory: int, input_stream: int) -> int:
    # IWICImagingFactory::CreateDecoderFromStream, vtable slot 4
    # (3=CreateDecoderFromFilename, 4=CreateDecoderFromStream).
    decoder_out = ctypes.c_void_p()
    hr = _invoke_hresult_method(
        factory,
        4,
        (ctypes.c_void_p, ctypes.POINTER(_GUID), wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)),
        (input_stream, None, _WIC_DECODE_METADATA_CACHE_ON_DEMAND, ctypes.byref(decoder_out)),
    )
    _check_hr(hr, "IWICImagingFactory::CreateDecoderFromStream")
    return int(decoder_out.value or 0)


def _wic_decoder_get_frame(decoder: int) -> int:
    # IWICBitmapDecoder::GetFrame, vtable slot 13 (3=QueryCapability,
    # 4=Initialize, 5=GetContainerFormat, 6=GetDecoderInfo, 7=CopyPalette,
    # 8=GetMetadataQueryReader, 9=GetPreview, 10=GetColorContexts,
    # 11=GetThumbnail, 12=GetFrameCount, 13=GetFrame).
    frame_out = ctypes.c_void_p()
    hr = _invoke_hresult_method(
        decoder,
        13,
        (wintypes.UINT, ctypes.POINTER(ctypes.c_void_p)),
        (0, ctypes.byref(frame_out)),
    )
    _check_hr(hr, "IWICBitmapDecoder::GetFrame")
    return int(frame_out.value or 0)


def _wic_create_encoder_png(factory: int) -> int:
    # IWICImagingFactory::CreateEncoder, vtable slot 8 (3=CreateDecoderFromFilename,
    # 4=CreateDecoderFromStream, 5=CreateDecoderFromFileHandle,
    # 6=CreateComponentInfo, 7=CreateDecoder, 8=CreateEncoder).
    container_format = _guid(_GUID_CONTAINER_FORMAT_PNG)
    encoder_out = ctypes.c_void_p()
    hr = _invoke_hresult_method(
        factory,
        8,
        (ctypes.POINTER(_GUID), ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)),
        (ctypes.byref(container_format), None, ctypes.byref(encoder_out)),
    )
    _check_hr(hr, "IWICImagingFactory::CreateEncoder")
    return int(encoder_out.value or 0)


def _wic_create_format_converter(factory: int) -> int:
    # IWICImagingFactory::CreateFormatConverter, vtable slot 10
    # (9=CreatePalette, 10=CreateFormatConverter).
    converter_out = ctypes.c_void_p()
    hr = _invoke_hresult_method(
        factory,
        10,
        (ctypes.POINTER(ctypes.c_void_p),),
        (ctypes.byref(converter_out),),
    )
    _check_hr(hr, "IWICImagingFactory::CreateFormatConverter")
    return int(converter_out.value or 0)


def _wic_format_converter_initialize(converter: int, *, source: int, dst_format: _GUID) -> None:
    # IWICFormatConverter::Initialize, vtable slot 8. IWICFormatConverter
    # extends IWICBitmapSource (GetSize=3, GetPixelFormat=4, GetResolution=5,
    # CopyPalette=6, CopyPixels=7), then adds Initialize=8, CanConvert=9.
    hr = _invoke_hresult_method(
        converter,
        8,
        (
            ctypes.c_void_p,
            ctypes.POINTER(_GUID),
            wintypes.UINT,
            ctypes.c_void_p,
            ctypes.c_double,
            wintypes.UINT,
        ),
        (
            source,
            ctypes.byref(dst_format),
            _WIC_BITMAP_DITHER_TYPE_NONE,
            None,
            0.0,
            _WIC_BITMAP_PALETTE_TYPE_CUSTOM,
        ),
    )
    _check_hr(hr, "IWICFormatConverter::Initialize")


def _wic_encoder_initialize(encoder: int, output_stream: int) -> None:
    # IWICBitmapEncoder::Initialize, vtable slot 3 (first method after IUnknown).
    hr = _invoke_hresult_method(
        encoder,
        3,
        (ctypes.c_void_p, wintypes.DWORD),
        (output_stream, _WIC_BITMAP_ENCODER_NO_CACHE),
    )
    _check_hr(hr, "IWICBitmapEncoder::Initialize")


def _wic_encoder_create_new_frame(encoder: int) -> tuple[int, int]:
    # IWICBitmapEncoder::CreateNewFrame, vtable slot 10 (3=Initialize,
    # 4=GetContainerFormat, 5=GetEncoderInfo, 6=SetColorContexts,
    # 7=SetPalette, 8=SetThumbnail, 9=SetPreview, 10=CreateNewFrame).
    frame_out = ctypes.c_void_p()
    property_bag_out = ctypes.c_void_p()
    hr = _invoke_hresult_method(
        encoder,
        10,
        (ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p)),
        (ctypes.byref(frame_out), ctypes.byref(property_bag_out)),
    )
    _check_hr(hr, "IWICBitmapEncoder::CreateNewFrame")
    return int(frame_out.value or 0), int(property_bag_out.value or 0)


def _wic_encoder_commit(encoder: int) -> None:
    # IWICBitmapEncoder::Commit, vtable slot 11 (9=SetPreview,
    # 10=CreateNewFrame, 11=Commit).
    hr = _invoke_hresult_method(encoder, 11, (), ())
    _check_hr(hr, "IWICBitmapEncoder::Commit")


def _wic_frame_encode_initialize(frame_encode: int) -> None:
    # IWICBitmapFrameEncode::Initialize, vtable slot 3. A NULL encoder-options
    # bag uses the PNG encoder's default settings.
    hr = _invoke_hresult_method(frame_encode, 3, (ctypes.c_void_p,), (None,))
    _check_hr(hr, "IWICBitmapFrameEncode::Initialize")


def _wic_frame_encode_set_size(frame_encode: int, *, width: int, height: int) -> None:
    # IWICBitmapFrameEncode::SetSize, vtable slot 4.
    hr = _invoke_hresult_method(
        frame_encode,
        4,
        (wintypes.UINT, wintypes.UINT),
        (width, height),
    )
    _check_hr(hr, "IWICBitmapFrameEncode::SetSize")


def _wic_frame_encode_negotiate_pixel_format(frame_encode: int) -> _GUID:
    # IWICBitmapFrameEncode::SetPixelFormat, vtable slot 6 (3=Initialize,
    # 4=SetSize, 5=SetResolution, 6=SetPixelFormat). Passing
    # GUID_WICPixelFormatDontCare asks the PNG encoder which pixel format it
    # wants to receive; the encoder overwrites the GUID in place with its
    # answer, which then drives the format converter below.
    pixel_format = _guid(_GUID_WIC_PIXEL_FORMAT_DONT_CARE)
    hr = _invoke_hresult_method(
        frame_encode,
        6,
        (ctypes.POINTER(_GUID),),
        (ctypes.byref(pixel_format),),
    )
    _check_hr(hr, "IWICBitmapFrameEncode::SetPixelFormat")
    return pixel_format


def _wic_frame_encode_write_source(frame_encode: int, converter: int) -> None:
    # IWICBitmapFrameEncode::WriteSource, vtable slot 11 (7=SetColorContexts,
    # 8=SetPalette, 9=SetThumbnail, 10=WritePixels, 11=WriteSource). A NULL
    # rect means "write the whole source image".
    hr = _invoke_hresult_method(
        frame_encode,
        11,
        (ctypes.c_void_p, ctypes.c_void_p),
        (converter, None),
    )
    _check_hr(hr, "IWICBitmapFrameEncode::WriteSource")


def _wic_frame_encode_commit(frame_encode: int) -> None:
    # IWICBitmapFrameEncode::Commit, vtable slot 12.
    hr = _invoke_hresult_method(frame_encode, 12, (), ())
    _check_hr(hr, "IWICBitmapFrameEncode::Commit")


# ---------------------------------------------------------------------------
# CF_DIB -> PNG pipeline.
# ---------------------------------------------------------------------------


def dib_bytes_to_png(dib_bytes: bytes) -> bytes | None:
    """Convert raw CF_DIB clipboard bytes to PNG bytes via WIC.

    Wraps the DIB as an in-memory .bmp file, decodes it with WIC's own BMP
    decoder (so bit-depth/palette/bitfield/orientation handling is WIC's
    problem, not ours), negotiates the PNG encoder's preferred pixel format,
    converts to it, and encodes.
    """

    prepared = _prepare_bmp_for_wic(dib_bytes)
    if prepared is None:
        return None
    bmp_bytes, header = prepared
    ole32 = _load_ole32()
    kernel32 = load_kernel32()
    if ole32 is None or kernel32 is None:
        return None
    owns_com = _com_initialize(ole32)
    try:
        return _wic_convert_bmp_to_png(ole32, kernel32, bmp_bytes, width=header.width, height=abs(header.height))
    finally:
        if owns_com:
            ole32.CoUninitialize()


def _prepare_bmp_for_wic(dib_bytes: bytes) -> tuple[bytes, DibInfoHeader] | None:
    """Parse the DIB header and wrap the payload as standalone .bmp file bytes."""

    header = parse_dib_info_header(dib_bytes)
    if header is None:
        return None
    bmp_bytes = build_bmp_file_bytes(dib_bytes, header=header)
    if bmp_bytes is None:
        return None
    return bmp_bytes, header


def _wic_convert_bmp_to_png(
    ole32: ctypes.CDLL,
    kernel32: ctypes.CDLL,
    bmp_bytes: bytes,
    *,
    width: int,
    height: int,
) -> bytes | None:
    """Run the decode -> convert -> encode WIC pipeline and release every pointer.

    Assumes COM is already initialized on this thread (see ``dib_bytes_to_png``).
    """

    factory = 0
    input_stream = 0
    output_stream = 0
    decoder = 0
    source_frame = 0
    converter = 0
    encoder = 0
    frame_encode = 0
    property_bag = 0
    input_global = 0
    try:
        factory = _create_wic_imaging_factory(ole32)
        input_global = _write_global_memory(kernel32, bmp_bytes)
        input_stream = _create_stream_on_hglobal(ole32, input_global, take_ownership=True)
        input_global = 0  # ownership transferred to the stream; do not free it below
        decoder = _wic_create_decoder_from_stream(factory, input_stream)
        source_frame = _wic_decoder_get_frame(decoder)

        output_stream = _create_stream_on_hglobal(ole32, 0, take_ownership=True)
        encoder = _wic_create_encoder_png(factory)
        _wic_encoder_initialize(encoder, output_stream)
        frame_encode, property_bag = _wic_encoder_create_new_frame(encoder)
        _wic_frame_encode_initialize(frame_encode)
        _wic_frame_encode_set_size(frame_encode, width=width, height=height)
        pixel_format = _wic_frame_encode_negotiate_pixel_format(frame_encode)

        converter = _wic_create_format_converter(factory)
        _wic_format_converter_initialize(converter, source=source_frame, dst_format=pixel_format)
        _wic_frame_encode_write_source(frame_encode, converter)
        _wic_frame_encode_commit(frame_encode)
        _wic_encoder_commit(encoder)

        return _read_stream_on_hglobal_bytes(ole32, kernel32, output_stream)
    finally:
        _release(property_bag)
        _release(frame_encode)
        _release(converter)
        _release(source_frame)
        _release(decoder)
        _release(encoder)
        _release(output_stream)
        _release(input_stream)
        if input_global:
            kernel32.GlobalFree(input_global)
        _release(factory)


__all__ = ["dib_bytes_to_png"]
