"""Windows process lifetime helpers for CEF helper launches."""

from __future__ import annotations

import ctypes
import os
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from typing import Protocol, cast

_SYNCHRONIZE = 0x00100000  # SYNCHRONIZE -- needed for WaitForSingleObject
_PROCESS_TERMINATE = 0x0001  # PROCESS_TERMINATE
_PROCESS_SET_QUOTA = 0x0100  # PROCESS_SET_QUOTA -- required by AssignProcessToJobObject
_THREAD_TERMINATE = 0x0001  # THREAD_TERMINATE -- required by CancelSynchronousIo
_PAGE_READWRITE = 0x04  # PAGE_READWRITE -- section protection for the key blob
_FILE_MAP_WRITE = 0x0002  # FILE_MAP_WRITE -- map the section to write the key blob
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9  # JobObjectExtendedLimitInformation
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
_WAIT_OBJECT_0 = 0x00000000  # WAIT_OBJECT_0 -- wait completed (process exited)
_ERROR_INVALID_PARAMETER = 87  # ERROR_INVALID_PARAMETER -- pid doesn't exist

_SetHandleInheritable = Callable[[int, bool], None]
_GetLastError = Callable[[], int]


class _WinDllFactory(Protocol):
    def __call__(self, name: str, *, use_last_error: bool = False) -> ctypes.CDLL: ...


class _IOCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JobObjectBasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _JobObjectExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobObjectBasicLimitInformation),
        ("IoInfo", _IOCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


@dataclass(slots=True)
class WindowsKillOnCloseJob:
    """Own a Windows Job Object that kills assigned processes when closed."""

    handle: int

    def close(self) -> None:
        handle = self.handle
        if handle == 0:
            return
        self.handle = 0
        close_windows_handle(handle)

    def close_checked(self) -> None:
        """Close the Job while retaining ownership if the Windows API fails."""

        handle = self.handle
        if handle == 0:
            return
        _close_windows_job_handle(handle)
        self.handle = 0


def open_current_process_watchdog_handle() -> int | None:
    """Return an inheritable real handle for the current process.

    GetCurrentProcess() returns a pseudo-handle; DuplicateHandle is needed to
    get a real, inheritable handle the child process can wait on.
    """

    if os.name != "nt":
        return None
    kernel32 = _kernel32()
    current_process = kernel32.GetCurrentProcess()
    duplicated = wintypes.HANDLE()
    ok = kernel32.DuplicateHandle(
        current_process,
        current_process,
        current_process,
        ctypes.byref(duplicated),
        _SYNCHRONIZE,
        True,  # bInheritHandle -- child must be able to wait on this
        0,
    )
    if not ok:
        return None
    handle = int(duplicated.value or 0)
    return handle if handle > 0 else None


def create_inheritable_key_section(blob: bytes) -> int | None:
    """Create an anonymous file mapping holding ``blob`` and return its handle.

    The keys are delivered to the helper through this section rather than the
    command line or environment, which other same-user processes can read. The
    handle is created non-inheritable; the launcher flips inheritance on for the
    duration of ``Popen`` and adds it to the child's explicit handle list, the
    same pattern used for the watchdog handle. The host closes its copy once the
    child has inherited one; the child reads the blob and closes its copy early.
    """

    if os.name != "nt" or not blob:
        return None
    kernel32 = _kernel32()
    size = len(blob)
    mapping = kernel32.CreateFileMappingW(
        ctypes.c_void_p(-1),  # INVALID_HANDLE_VALUE -- back the section by the page file
        None,
        wintypes.DWORD(_PAGE_READWRITE),
        wintypes.DWORD(0),
        wintypes.DWORD(size),
        None,
    )
    mapping_handle = int(mapping or 0)
    if mapping_handle <= 0:
        return None
    view = kernel32.MapViewOfFile(
        wintypes.HANDLE(mapping_handle),
        wintypes.DWORD(_FILE_MAP_WRITE),
        wintypes.DWORD(0),
        wintypes.DWORD(0),
        ctypes.c_size_t(size),
    )
    if not view:
        close_windows_handle(mapping_handle)
        return None
    try:
        ctypes.memmove(view, blob, size)
    finally:
        kernel32.UnmapViewOfFile(ctypes.c_void_p(view))
    return mapping_handle


def create_control_wakeup_event() -> int | None:
    """Create an auto-reset event the helper waits on for instant control wakeups.

    The host signals this event right after appending a control command so the
    helper drains it immediately instead of waiting out a polling interval. The
    handle is created non-inheritable; the launcher flips inheritance on for the
    duration of ``Popen`` and adds it to the child's explicit handle list, the
    same pattern used for the watchdog handle and the key section. Unlike those,
    the host keeps its own copy open for the helper's whole lifetime so it can
    call ``SetEvent``; it is closed when the helper process is released.

    This is a latency/efficiency optimization only: if it cannot be created the
    helper still works through its polling fallback, so callers must fail open.
    """

    if os.name != "nt":
        return None
    kernel32 = _kernel32()
    handle = kernel32.CreateEventW(
        None,  # default security descriptor -- the per-user data root already confines it
        wintypes.BOOL(False),  # bManualReset=False -> auto-reset: one wake per signal
        wintypes.BOOL(False),  # bInitialState=False -> starts non-signaled
        None,  # anonymous: delivered by handle inheritance, never by a guessable name
    )
    handle_int = int(handle or 0)
    return handle_int if handle_int > 0 else None


def create_control_pipe(buffer_size: int = 65536) -> tuple[int, int] | None:
    """Create a non-inheritable anonymous pipe for Windows control commands."""

    if os.name != "nt":
        return None
    kernel32 = _kernel32()
    read_handle = wintypes.HANDLE()
    write_handle = wintypes.HANDLE()
    pipe_size = max(0, int(buffer_size))
    ok = kernel32.CreatePipe(
        ctypes.byref(read_handle),
        ctypes.byref(write_handle),
        None,
        wintypes.DWORD(pipe_size),
    )
    if not ok:
        return None
    read_int = int(read_handle.value or 0)
    write_int = int(write_handle.value or 0)
    if read_int <= 0 or write_int <= 0:
        close_windows_handle(read_int)
        close_windows_handle(write_int)
        return None
    return read_int, write_int


def write_windows_pipe(handle: int, payload: bytes, *, progress: Callable[[], None] | None = None) -> None:
    """Write all bytes to a Windows pipe handle, checking progress before each system write."""

    if os.name != "nt" or handle <= 0:
        raise OSError("Windows pipe handle is unavailable")
    if not payload:
        return
    kernel32 = _kernel32()
    offset = 0
    while offset < len(payload):
        chunk = bytes(payload[offset : offset + 0x4000])
        buffer = ctypes.create_string_buffer(chunk)
        written = wintypes.DWORD(0)
        if progress is not None:
            progress()
        ok = kernel32.WriteFile(
            wintypes.HANDLE(handle),
            buffer,
            wintypes.DWORD(len(chunk)),
            ctypes.byref(written),
            None,
        )
        if not ok:
            raise _last_windows_os_error()
        count = int(written.value)
        if count <= 0:
            raise OSError("incomplete Windows pipe write")
        offset += count


def cancel_synchronous_io_for_thread(thread_id: int | None) -> None:
    """Best-effort cancellation for a thread blocked in synchronous Win32 I/O."""

    if os.name != "nt" or thread_id is None or thread_id <= 0:
        return
    kernel32 = _kernel32()
    thread = kernel32.OpenThread(_THREAD_TERMINATE, False, wintypes.DWORD(thread_id))
    thread_int = int(thread or 0)
    if thread_int <= 0:
        return
    try:
        kernel32.CancelSynchronousIo(wintypes.HANDLE(thread_int))
    finally:
        kernel32.CloseHandle(wintypes.HANDLE(thread_int))


def signal_control_wakeup_event(handle: int | None) -> None:
    """Wake the helper's control reader by signaling its wakeup event."""

    if os.name != "nt" or handle is None or handle <= 0:
        return
    kernel32 = _kernel32()
    kernel32.SetEvent(wintypes.HANDLE(handle))


def close_windows_handle(handle: int | None) -> None:
    """Close one Win32 handle if it is valid in this process."""

    if os.name != "nt" or handle is None or handle <= 0:
        return
    kernel32 = _kernel32()
    kernel32.CloseHandle(wintypes.HANDLE(handle))


def _close_windows_job_handle(handle: int) -> None:
    """Close a Job handle without discarding ownership when the API fails."""

    if os.name != "nt" or handle <= 0:
        return
    kernel32 = _kernel32()
    if not kernel32.CloseHandle(wintypes.HANDLE(handle)):
        raise _last_windows_os_error()


def set_windows_handle_inheritable(handle: int, inheritable: bool) -> None:
    """Set the inheritance flag on one Win32 handle."""

    if os.name != "nt" or handle <= 0:
        return
    set_handle_inheritable = getattr(os, "set_handle_inheritable", None)
    if not callable(set_handle_inheritable):
        return
    cast(_SetHandleInheritable, set_handle_inheritable)(handle, inheritable)


def windows_process_is_alive(process_id: int) -> bool:
    """Return whether a Windows process id should be treated as alive."""

    if os.name != "nt" or process_id <= 0:
        return False
    try:
        kernel32 = _kernel32()
        process_handle = kernel32.OpenProcess(
            _SYNCHRONIZE,
            False,
            wintypes.DWORD(process_id),
        )
    except OSError:
        return True
    process_handle_int = int(process_handle or 0)
    if process_handle_int <= 0:
        last_error = _last_windows_error()
        if last_error == _ERROR_INVALID_PARAMETER:
            return False
        # Unknown query failures must not authorize stale cleanup or hard-kill paths.
        return True
    try:
        # timeout=0: poll only -- don't block, just check whether the object is signaled
        wait_result = kernel32.WaitForSingleObject(
            wintypes.HANDLE(process_handle_int),
            wintypes.DWORD(0),
        )
    except OSError:
        return True
    finally:
        kernel32.CloseHandle(wintypes.HANDLE(process_handle_int))
    if wait_result == _WAIT_OBJECT_0:
        return False
    return True


def create_kill_on_close_job_for_process(process_id: int) -> WindowsKillOnCloseJob | None:
    """Create a kill-on-close Job Object and assign one child process to it."""

    if os.name != "nt" or process_id <= 0:
        return None
    kernel32 = _kernel32()
    job = kernel32.CreateJobObjectW(None, None)
    job_handle = int(job or 0)
    if job_handle <= 0:
        return None
    job_wrapper = WindowsKillOnCloseJob(handle=job_handle)
    limits = _JobObjectExtendedLimitInformation()
    limits.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    configured = kernel32.SetInformationJobObject(
        wintypes.HANDLE(job_handle),
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(limits),
        ctypes.sizeof(limits),
    )
    if not configured:
        job_wrapper.close()
        return None
    process_handle = kernel32.OpenProcess(
        _PROCESS_TERMINATE | _PROCESS_SET_QUOTA,
        False,
        wintypes.DWORD(process_id),
    )
    process_handle_int = int(process_handle or 0)
    if process_handle_int <= 0:
        job_wrapper.close()
        return None
    assigned = kernel32.AssignProcessToJobObject(
        wintypes.HANDLE(job_handle),
        wintypes.HANDLE(process_handle_int),
    )
    close_windows_handle(process_handle_int)
    if not assigned:
        job_wrapper.close()
        return None
    return job_wrapper


def windows_process_executable(pid: int) -> str | None:
    """Return the running process image, including long paths, without opening it for writing."""
    if pid <= 0 or os.name != "nt":
        return None
    kernel = _kernel32()
    query = kernel.QueryFullProcessImageNameW
    query.argtypes = (ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32))
    handle = kernel.OpenProcess(0x1000, 0, pid)
    if not handle:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        length = ctypes.c_uint32(len(buffer))
        return buffer.value if query(handle, 0, buffer, ctypes.byref(length)) else None
    finally:
        kernel.CloseHandle(handle)


def _kernel32() -> ctypes.CDLL:
    win_dll_factory = getattr(ctypes, "WinDLL", None)
    if not callable(win_dll_factory):
        raise OSError("WinDLL is unavailable outside Windows")
    kernel32 = cast(_WinDllFactory, win_dll_factory)("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.DuplicateHandle.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    kernel32.DuplicateHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.CreateFileMappingW.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPCWSTR,
    ]
    kernel32.CreateFileMappingW.restype = wintypes.HANDLE
    kernel32.MapViewOfFile.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_size_t,
    ]
    kernel32.MapViewOfFile.restype = wintypes.LPVOID
    kernel32.UnmapViewOfFile.argtypes = [wintypes.LPCVOID]
    kernel32.UnmapViewOfFile.restype = wintypes.BOOL
    kernel32.CreateEventW.argtypes = [
        wintypes.LPVOID,
        wintypes.BOOL,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.SetEvent.argtypes = [wintypes.HANDLE]
    kernel32.SetEvent.restype = wintypes.BOOL
    _configure_kernel32_control_pipe(kernel32)
    return kernel32


def _configure_kernel32_control_pipe(kernel32: ctypes.CDLL) -> None:
    kernel32.CreatePipe.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    kernel32.CreatePipe.restype = wintypes.BOOL
    kernel32.WriteFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPCVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    kernel32.WriteFile.restype = wintypes.BOOL
    kernel32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenThread.restype = wintypes.HANDLE
    kernel32.CancelSynchronousIo.argtypes = [wintypes.HANDLE]
    kernel32.CancelSynchronousIo.restype = wintypes.BOOL


def _last_windows_error() -> int:
    get_last_error = getattr(ctypes, "get_last_error", None)
    if not callable(get_last_error):
        return 0
    return int(cast(_GetLastError, get_last_error)())


def _last_windows_os_error() -> OSError:
    win_error = getattr(ctypes, "WinError", None)
    if callable(win_error):
        return cast(OSError, win_error(_last_windows_error()))
    return OSError(_last_windows_error(), "Windows API call failed")


__all__ = [
    "WindowsKillOnCloseJob",
    "cancel_synchronous_io_for_thread",
    "close_windows_handle",
    "create_control_pipe",
    "create_control_wakeup_event",
    "create_inheritable_key_section",
    "create_kill_on_close_job_for_process",
    "open_current_process_watchdog_handle",
    "set_windows_handle_inheritable",
    "signal_control_wakeup_event",
    "write_windows_pipe",
    "windows_process_is_alive",
]
