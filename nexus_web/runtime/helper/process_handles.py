"""Helper process resource handles with explicit close ordering."""

from __future__ import annotations

import os
from dataclasses import dataclass

from ...cef.control import (
    close_helper_control_anchor,
    close_helper_control_writer,
    register_windows_control_pipe_writer,
)
from ...cef.windows_lifecycle import (
    WindowsKillOnCloseJob,
    close_windows_handle,
    create_control_pipe,
    create_control_wakeup_event,
    create_inheritable_key_section,
    open_current_process_watchdog_handle,
)
from ...identity.paths import WebHelperDataPaths


@dataclass(slots=True)
class HelperProcessHandles:
    """Own helper process resources that need explicit close ordering."""

    host_watchdog_write_fd: int | None = None
    host_watchdog_handle: int | None = None
    key_section_handle: int | None = None
    control_event_handle: int | None = None
    control_pipe_read_handle: int | None = None
    windows_job: WindowsKillOnCloseJob | None = None
    control_anchor_fd: int | None = None

    def open_host_watchdog(self) -> int | None:
        if os.name != "posix":
            return None
        self.close_host_watchdog()
        try:
            read_fd, write_fd = os.pipe()
        except OSError:
            return None
        # helper holds the read end; when host exits the write end closes
        # automatically (CLOEXEC default), which gives the helper an EOF signal.
        os.set_inheritable(read_fd, True)
        # host never reads from this pipe -- keep it non-inheritable so CEF
        # grandchild processes don't accidentally inherit a stale fd.
        os.set_inheritable(write_fd, False)
        self.host_watchdog_write_fd = write_fd
        return read_fd

    def open_windows_host_watchdog(self) -> int | None:
        if os.name != "nt":
            return None
        self.close_windows_host_watchdog()
        handle = open_current_process_watchdog_handle()
        self.host_watchdog_handle = handle
        return handle

    def close_host_watchdog(self) -> None:
        fd = self.host_watchdog_write_fd
        if fd is not None:
            self.host_watchdog_write_fd = None
            self.close_fd(fd)
        self.close_windows_host_watchdog()

    def close_windows_host_watchdog(self) -> None:
        handle = self.host_watchdog_handle
        if handle is None:
            return
        self.host_watchdog_handle = None
        close_windows_handle(handle)

    def open_key_section(self, blob: bytes) -> int | None:
        if os.name != "nt":
            return None
        self.close_key_section()
        handle = create_inheritable_key_section(blob)
        self.key_section_handle = handle
        return handle

    def close_key_section(self) -> None:
        handle = self.key_section_handle
        if handle is None:
            return
        self.key_section_handle = None
        close_windows_handle(handle)

    def open_control_event(self) -> int | None:
        if os.name != "nt":
            return None
        self.close_control_event()
        handle = create_control_wakeup_event()
        self.control_event_handle = handle
        return handle

    def close_control_event(self) -> None:
        handle = self.control_event_handle
        if handle is None:
            return
        self.control_event_handle = None
        close_windows_handle(handle)

    def open_control_pipe(self, helper_paths: WebHelperDataPaths) -> int | None:
        if os.name != "nt":
            return None
        self.close_control_pipe(helper_paths)
        handles = create_control_pipe()
        if handles is None:
            return None
        read_handle, write_handle = handles
        self.control_pipe_read_handle = read_handle
        try:
            register_windows_control_pipe_writer(helper_paths, write_handle)
        except (OSError, RuntimeError) as exc:
            self.close_control_pipe_read()
            raise OSError(f"Windows helper control pipe writer could not be registered: {exc}") from exc
        return read_handle

    def close_control_pipe_read(self) -> None:
        handle = self.control_pipe_read_handle
        if handle is None:
            return
        self.control_pipe_read_handle = None
        close_windows_handle(handle)

    def close_control_pipe(self, helper_paths: WebHelperDataPaths | None) -> None:
        self.close_control_pipe_read()
        if helper_paths is not None:
            close_helper_control_writer(helper_paths)

    def close_control_anchor(self) -> None:
        fd = self.control_anchor_fd
        self.control_anchor_fd = None
        try:
            close_helper_control_anchor(fd)
        except OSError:
            return

    def close_windows_job(self) -> None:
        job = self.windows_job
        if job is None:
            return
        self.windows_job = None
        job.close()

    @staticmethod
    def close_fd(fd: int | None) -> None:
        if fd is None:
            return
        try:
            os.close(fd)
        except OSError:
            return


__all__ = ["HelperProcessHandles"]
