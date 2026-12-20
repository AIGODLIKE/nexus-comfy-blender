"""Run the installed Windows Helper frame and Resource IO smoke test."""

from __future__ import annotations

import argparse
import base64
import os
import struct
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Callable, Protocol, cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_repo_root_module = import_module("nexus_web.build_scripts._shared.repo" if __package__ else "_shared.repo")
_ensure_repo_root_on_path = cast(Callable[[], Path], _repo_root_module.ensure_repo_root_on_path)
_ensure_repo_root_on_path()

from nexus_web.build_scripts.windows.helper_resource_smoke import (
    WindowsHelperResourceSmoke,
    bind_windows_helper_resource_smoke,
    prepare_windows_helper_resource_smoke,
    verify_windows_helper_resource_smoke,
    wait_windows_helper_trusted_context,
    windows_helper_resource_smoke_script,
)
from nexus_web.cef.args import HelperFrameChannel, HelperSurfaceLaunch
from nexus_web.cef.protocol import (
    format_create_surface_command,
    format_javascript_command,
    format_quit_command,
    format_status_command,
)
from nexus_web.cef.secret_keys import (
    HelperSecretKeys,
    generate_control_key,
    helper_secret_blob,
    host_frame_master_key,
    sign_control_line,
)
from nexus_web.cef.windows_lifecycle import (
    close_windows_handle,
    create_control_pipe,
    create_control_wakeup_event,
    create_inheritable_key_section,
    set_windows_handle_inheritable,
    signal_control_wakeup_event,
    write_windows_pipe,
)
from nexus_web.identity.provider_build import frozen_preload_manifest, require_current_build_identity
from nexus_web.native.bridge_contract import WINDOWS_SHARED_FRAME_CHANNEL_PREFIX
from nexus_web.runtime.helper.page_faults import PAGE_FAULT_AREA_SIZE, PAGE_FAULT_COUNT, PAGE_FAULT_SIZE
from nexus_web.runtime.helper.preload import encode_preload_resources
from nexus_web.runtime.helper.upstream import HostUpstreamChannel, UpstreamRawEvent, create_host_upstream_channel
from nexus_web.runtime.preload import _prepare


class _WindowsStartupInfo(Protocol):
    lpAttributeList: dict[str, list[int]]


class _WindowsStartupInfoFactory(Protocol):
    def __call__(self) -> _WindowsStartupInfo: ...


@dataclass(slots=True)
class _SmokeControl:
    resources: WindowsHelperResourceSmoke
    read_handle: int
    write_handle: int
    key_handle: int
    control_wakeup_handle: int
    upstream: HostUpstreamChannel
    upstream_handle: int
    keys: HelperSecretKeys
    sequence: int = 68

    def next_sequence(self) -> int:
        self.sequence += 1
        return self.sequence


def _wait_file(path: Path, timeout_ms: int) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.1)
    return path.exists()


def _wait_text(path: Path, pattern: str, timeout_ms: int) -> bool:
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        if path.exists() and pattern in path.read_text(encoding="utf-8", errors="replace"):
            return True
        time.sleep(0.1)
    return path.exists() and pattern in path.read_text(encoding="utf-8", errors="replace")


def _signed(command: str, control_key: bytes) -> bytes:
    base = command.removesuffix("\n")
    return (sign_control_line(control_key, base) + "\n").encode()


def _startup_info(handles: list[int]) -> _WindowsStartupInfo:
    startupinfo_factory = getattr(subprocess, "STARTUPINFO", None)
    if not callable(startupinfo_factory):
        raise RuntimeError("Windows subprocess startup information is unavailable.")
    startupinfo = cast(_WindowsStartupInfoFactory, startupinfo_factory)()
    startupinfo.lpAttributeList = {"handle_list": handles}
    return startupinfo


def _create_surface_command(*, sequence: int, resources: WindowsHelperResourceSmoke, preload_fingerprint: str) -> str:
    return format_create_surface_command(
        sequence=sequence,
        surface=HelperSurfaceLaunch(
            surface_id="surface.smoke",
            url=resources.page_url,
            frame_channel=HelperFrameChannel(
                transport="windows_shared_memory",
                channel_id=f"{WINDOWS_SHARED_FRAME_CHANNEL_PREFIX}smoke_slot:smoke1",
            ),
            width=800,
            height=450,
            scale_factor=1.0,
            cef_target_fps=120,
            transparent=False,
            resource_root_path=str(resources.page_root),
        ),
        frame_auth_token="",
        frame_file="",
        browser_state_key="runtime/default",
        preload_fingerprint=preload_fingerprint,
    )


@contextmanager
def _open_smoke_control(resource_base: Path) -> Iterator[_SmokeControl]:
    resources = prepare_windows_helper_resource_smoke(resource_base)
    pipe = create_control_pipe()
    if pipe is None:
        raise RuntimeError("failed to create smoke control pipe")
    read_handle, write_handle = pipe
    with ExitStack() as cleanup:
        cleanup.callback(close_windows_handle, read_handle)
        cleanup.callback(close_windows_handle, write_handle)
        keys = HelperSecretKeys(
            control_key=generate_control_key(),
            frame_master_key=host_frame_master_key(),
        )
        key_handle = create_inheritable_key_section(helper_secret_blob(keys))
        if key_handle is None:
            raise RuntimeError("failed to create smoke key section")
        cleanup.callback(close_windows_handle, key_handle)
        control_wakeup_handle = create_control_wakeup_event()
        if control_wakeup_handle is None:
            raise RuntimeError("failed to create smoke control wakeup event")
        cleanup.callback(close_windows_handle, control_wakeup_handle)
        upstream = create_host_upstream_channel()
        cleanup.callback(upstream.close)
        upstream_handle = upstream.transfer_handle
        if upstream_handle is None:
            raise RuntimeError("failed to create smoke upstream channel")
        yield _SmokeControl(
            resources=resources,
            read_handle=read_handle,
            write_handle=write_handle,
            key_handle=key_handle,
            control_wakeup_handle=control_wakeup_handle,
            upstream=upstream,
            upstream_handle=upstream_handle,
            keys=keys,
        )


def _send_control(control: _SmokeControl, command: str) -> None:
    write_windows_pipe(control.write_handle, _signed(command, control.keys.control_key))
    signal_control_wakeup_event(control.control_wakeup_handle)


def _send_control_many(control: _SmokeControl, commands: tuple[str, ...]) -> None:
    payload = b"".join(_signed(command, control.keys.control_key) for command in commands)
    write_windows_pipe(control.write_handle, payload)
    signal_control_wakeup_event(control.control_wakeup_handle)


def _launch_helper(
    *,
    control: _SmokeControl,
    installed_exe: Path,
    result_root: Path,
    cef_root: Path,
    cache_root: Path,
    ack_file: Path,
    stdout_path: Path,
    stderr_path: Path,
) -> subprocess.Popen[bytes]:
    resources = control.resources
    handles = [control.read_handle, control.key_handle, control.control_wakeup_handle, control.upstream_handle]
    for handle in handles:
        set_windows_handle_inheritable(handle, True)
    args = [
        str(installed_exe),
        f"--result-dir={result_root}",
        f"--nexus-web-ui-cef-root-dir={cef_root}",
        f"--nexus-web-ui-cache-dir={cache_root}",
        f"--nexus-web-ui-resource-cache-dir={resources.root}",
        f"--nexus-web-ui-control-handle={control.read_handle}",
        f"--nexus-web-ui-control-wakeup-handle={control.control_wakeup_handle}",
        f"--nexus-web-ui-key-handle={control.key_handle}",
        f"--nexus-web-ui-upstream-handle={control.upstream_handle}",
        f"--nexus-web-ui-upstream-slot-count={control.upstream.slot_count}",
        f"--nexus-web-ui-upstream-payload-capacity={control.upstream.payload_capacity}",
        f"--nexus-web-ui-upstream-epoch={control.upstream.epoch}",
        f"--nexus-web-ui-control-ack-file={ack_file}",
        f"--nexus-web-ui-host-pid={os.getpid()}",
        "--timeout-ms=30000",
        "--lang=en-US",
        "--disable-gpu-vsync",
    ]
    try:
        with stdout_path.open("wb") as stdout, stderr_path.open("wb") as stderr:
            return subprocess.Popen(
                args,
                cwd=str(installed_exe.parent),
                stdin=subprocess.DEVNULL,
                stdout=stdout,
                stderr=stderr,
                close_fds=True,
                startupinfo=_startup_info(handles),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
    finally:
        for handle in handles:
            set_windows_handle_inheritable(handle, False)


def _exercise_helper(control: _SmokeControl, *, result_root: Path, ack_file: Path) -> None:
    resources = control.resources
    helper_log = result_root / "nexus_web_ui_runtime.log"
    if not _wait_file(helper_log, 10000):
        raise RuntimeError(f"helper log not found: {helper_log}")
    preload = _prepare(require_current_build_identity(), frozen_preload_manifest())
    payload = encode_preload_resources(preload, epoch=control.upstream.epoch)
    _send_control(control, f"v2 1 - prepare_preload {payload}\n")
    if not _wait_text(ack_file, "v2_ack 1 - prepare_preload ok", 5000):
        raise RuntimeError("preload preparation ack not received")
    _verify_fault_capacity(control, ack_file=ack_file, fingerprint=preload.identity.fingerprint)
    _send_control(
        control,
        _create_surface_command(sequence=68, resources=resources, preload_fingerprint=preload.identity.fingerprint),
    )
    if not _wait_text(ack_file, "v2_ack 68 surface.smoke create_surface ok", 15000):
        raise RuntimeError("create_surface ack not received")
    if not _wait_text(helper_log, "frame_handoff: published", 30000):
        raise RuntimeError("accelerated frame publish not observed")
    session_id, document_id = wait_windows_helper_trusted_context(
        control.upstream,
        "surface.smoke",
        timeout_ms=15000,
        acknowledge=lambda events: _ack_upstream(control, events),
    )
    _verify_canceled_reload(control)
    bind_windows_helper_resource_smoke(resources, session_id=session_id, document_id=document_id)
    status_sequence = control.next_sequence()
    _send_control(control, format_status_command(sequence=status_sequence))
    if not _wait_text(ack_file, f"v2_ack {status_sequence} - status ok", 5000):
        raise RuntimeError("status ack not received after WebUI context")

    javascript_command = format_javascript_command(
        sequence=control.next_sequence(),
        surface_id="surface.smoke",
        script=windows_helper_resource_smoke_script(resources),
    )
    status_sequence = control.next_sequence()
    _send_control_many(control, (javascript_command, format_status_command(sequence=status_sequence)))
    if not _wait_text(ack_file, f"v2_ack {status_sequence} - status ok", 5000):
        raise RuntimeError("status ack not received after resource smoke javascript")
    resource_error = verify_windows_helper_resource_smoke(resources)
    if resource_error is not None:
        raise RuntimeError(resource_error)
    quit_sequence = control.next_sequence()
    _send_control(control, format_quit_command(sequence=quit_sequence))
    if not _wait_text(ack_file, f"v2_ack {quit_sequence} - quit ok", 5000):
        raise RuntimeError("quit ack not received")


def _verify_fault_capacity(control: _SmokeControl, *, ack_file: Path, fingerprint: str) -> None:
    # This isolated helper has no pages yet. Seed terminal records to exercise
    # actual admission and consumption without launching 64 failing browsers.
    channel = control.upstream
    for index in range(PAGE_FAULT_COUNT):
        surface = b"smoke.retained"
        document = f"document-{index}".encode()
        reason = b"initialization_failed"
        record = bytearray(PAGE_FAULT_SIZE)
        struct.pack_into(
            "<B7xQQIII4x", record, 0, 2, channel.epoch, index + 1, len(surface), len(document), len(reason)
        )
        struct.pack_into("<QQ", record, 488, 1, index + 1)
        record[40 : 40 + len(surface)] = surface
        record[104 : 104 + len(document)] = document
        record[232 : 232 + len(reason)] = reason
        channel._memory.write(channel.size - PAGE_FAULT_AREA_SIZE + index * PAGE_FAULT_SIZE, bytes(record))
    retained = channel.read_page_faults()
    if len(retained) != PAGE_FAULT_COUNT:
        raise RuntimeError("fault capacity fixture was not retained")
    _send_control(
        control, _create_surface_command(sequence=2, resources=control.resources, preload_fingerprint=fingerprint)
    )
    if not _wait_text(ack_file, "v2_ack 2 surface.smoke create_surface failed", 5000):
        raise RuntimeError("fault capacity exhaustion did not reject browser creation")
    if channel.read_page_faults() != retained:
        raise RuntimeError("rejected creation overwrote unconsumed faults")
    acknowledgements = tuple(
        f"v2 {index + 3} {fault.surface_id} ack_page_fault {fault.epoch} {fault.sequence} "
        f"{base64.b64encode(fault.document_id.encode()).decode()}\n"
        for index, fault in enumerate(retained)
    )
    _send_control_many(control, (*acknowledgements, format_status_command(sequence=67)))
    if not _wait_text(ack_file, "v2_ack 67 - status ok", 5000) or channel.read_page_faults():
        raise RuntimeError("fault consumption did not restore browser admission")


def _verify_canceled_reload(control: _SmokeControl) -> None:
    # Both commands run in one UI-thread control batch, before reload commits.
    # The following resource check must still use the original document binding.
    _send_control_many(
        control,
        (
            f"v2 {control.next_sequence()} surface.smoke browser_reload\n",
            f"v2 {control.next_sequence()} surface.smoke browser_stop\n",
        ),
    )
    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        if control.upstream.read_page_faults():
            raise RuntimeError("canceling reload invalidated the current page initialization")
        events = control.upstream.drain(max_events=3)
        _ack_upstream(control, events)
        if any(event.kind in {"context_created", "context_released"} for event in events):
            raise RuntimeError("reload committed despite synchronous cancellation")
        time.sleep(0.01)


def _ack_upstream(control: _SmokeControl, events: tuple[UpstreamRawEvent, ...]) -> None:
    if not events:
        return
    receipts = " ".join(f"{event.sequence} {0 if event.kind in {'ordered', 'latest'} else 2}" for event in events)
    _send_control(
        control, f"v2 {control.next_sequence()} - upstream_consumed {control.upstream.epoch} {len(events)} {receipts}\n"
    )


def _wait_for_orderly_exit(helper: subprocess.Popen[bytes], stderr_path: Path) -> None:
    orderly_exit_timeout_seconds = 15.0
    try:
        exit_code = helper.wait(timeout=orderly_exit_timeout_seconds)
    except subprocess.TimeoutExpired as exc:
        helper.terminate()
        try:
            helper.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            helper.kill()
            helper.wait(timeout=2.0)
        raise RuntimeError(
            f"helper did not exit within {orderly_exit_timeout_seconds:.0f} seconds after quit ack"
        ) from exc
    if exit_code != 0:
        raise RuntimeError(f"helper exited with code {exit_code}")
    stderr_text = stderr_path.read_text(encoding="utf-8", errors="replace")
    if "Cannot create profile at path" in stderr_text:
        raise RuntimeError("helper failed to create the browser-state profile")


def run_smoke(
    *,
    installed_exe: Path,
    result_root: Path,
    cef_root: Path,
    cache_root: Path,
    ack_file: Path,
    stdout_path: Path,
    stderr_path: Path,
    resource_base: Path,
) -> None:
    cef_root = cef_root.resolve()
    cache_root = cache_root.resolve()
    if not cache_root.is_relative_to(cef_root):
        raise RuntimeError("Smoke process cache must be inside the CEF browser cache root.")
    runtime_root = installed_exe.resolve().parent
    if cef_root.is_relative_to(runtime_root) or cache_root.is_relative_to(runtime_root):
        raise RuntimeError("Smoke browser cache must be outside the installed runtime directory.")
    with _open_smoke_control(resource_base) as control:
        helper = _launch_helper(
            control=control,
            installed_exe=installed_exe,
            result_root=result_root,
            cef_root=cef_root,
            cache_root=cache_root,
            ack_file=ack_file,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
        )
        try:
            _exercise_helper(control, result_root=result_root, ack_file=ack_file)
            _wait_for_orderly_exit(helper, stderr_path)
        finally:
            if helper.poll() is None:
                helper.kill()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("installed_exe", type=Path)
    parser.add_argument("result_root", type=Path)
    parser.add_argument("cef_root", type=Path)
    parser.add_argument("cache_root", type=Path)
    parser.add_argument("ack_file", type=Path)
    parser.add_argument("stdout_path", type=Path)
    parser.add_argument("stderr_path", type=Path)
    parser.add_argument("resource_base", type=Path)
    args = parser.parse_args()
    try:
        run_smoke(
            installed_exe=args.installed_exe,
            result_root=args.result_root,
            cef_root=args.cef_root,
            cache_root=args.cache_root,
            ack_file=args.ack_file,
            stdout_path=args.stdout_path,
            stderr_path=args.stderr_path,
            resource_base=args.resource_base,
        )
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise SystemExit(str(exc)) from exc
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
