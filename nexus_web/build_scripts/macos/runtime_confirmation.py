"""Isolated Blender execution confirmation for a sealed maintainer installation."""

from __future__ import annotations

import json
import os
import plistlib
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

from nexus_web.build_scripts._shared.probe_cleanup import stop_probe_helpers
from nexus_web.build_scripts._shared.repo import write_line
from nexus_web.contracts.json import is_object_mapping
from nexus_web.identity.runtime import CACHE_DIR_ENV_NAME, DATA_DIR_ENV_NAME
from nexus_web.runtime.availability.package.install_model import PublicRuntimeInstallError

_PROBE = r"""
import ctypes, importlib, json, os, subprocess, sys, time, traceback
from pathlib import Path

config = json.loads(Path(sys.argv[-1]).read_text())
sys.path.insert(0, config["repo"])
bpy = importlib.import_module("bpy")
if Path(bpy.utils.user_resource("CONFIG")).resolve() != Path(config["config_root"]).resolve():
    raise RuntimeError("Blender configuration escaped installation confirmation isolation")
if not Path(bpy.app.tempdir).resolve().is_relative_to(Path(config["temporary_root"]).resolve()):
    raise RuntimeError("Blender temporary files escaped installation confirmation isolation")
bpy.context.preferences.filepaths.use_auto_save_temporary_files = False
import nexus_web
from nexus_web import web
from nexus_web.runtime.gateway.helper import get_helper_status, stop_helper
from nexus_web.runtime.gateway.sessions import get_draw_diagnostics, list_sessions
from nexus_web.cef.process_control import macos_process_executable

nexus_web.register_provider()
plugin = None
started = time.monotonic()


def finish(error=None):
    global plugin
    result = {"ok": error is None, "error": error}
    try:
        if error is None:
            helper = get_helper_status()
            if type(helper.pid) is not int or helper.pid <= 0:
                raise RuntimeError("Runtime has no confirmed live process")
            actual = macos_process_executable(helper.pid)
            expected = Path(config["app"]) / "Contents/MacOS/NexusWebUIRuntime"
            try:
                same_executable = actual is not None and Path(actual).samefile(expected)
            except OSError:
                same_executable = False
            if not same_executable:
                raise RuntimeError(f"Runtime executable does not match selected application: {actual}")
            system = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            system._dyld_image_count.restype = ctypes.c_uint32
            system._dyld_get_image_name.argtypes = (ctypes.c_uint32,)
            system._dyld_get_image_name.restype = ctypes.c_char_p
            images = [os.fsdecode(system._dyld_get_image_name(i)) for i in range(system._dyld_image_count())]
            bridge = Path(config["repo"]) / "nexus_web/bundles/macos/arm64/libnexus_web_bridge_macos_arm64.dylib"
            if not any(Path(name).resolve() == bridge.resolve() for name in images):
                raise RuntimeError("Selected bridge was not loaded by Blender")
            from contextlib import closing
            from nexus_web.runtime.helper.upstream import create_host_upstream_channel
            from nexus_web.runtime.helper.page_faults import PAGE_FAULT_AREA_SIZE, PAGE_FAULT_SIZE
            import struct
            with closing(create_host_upstream_channel(slot_count=4, payload_capacity=128)) as channel:
                reader = channel._native_reader
                native_copy = reader._copy_fault
                calls = [0]
                def counted(*args):
                    calls[0] += 1
                    return native_copy(*args)
                reader._copy_fault = counted
                start = channel.size - PAGE_FAULT_AREA_SIZE
                assert channel.read_page_faults() == () and calls[0] == 1
                record = bytearray(PAGE_FAULT_SIZE)
                struct.pack_into("<B7xQQIII4x", record, 0, 2, channel.epoch, 1, 7, 8, 7)
                struct.pack_into("<QQ", record, 488, 1, 1)
                record[40:47], record[104:112], record[232:239] = b"surface", b"document", b"failure"
                channel._memory.write(start, bytes(record))
                first = channel.read_page_faults()
                assert len(first) == 1 and calls[0] == 2
                assert channel.read_page_faults() == first and calls[0] == 3
                assert channel._memory.read_u8(start) == 2
                legacy = reader._library.nexus_web_bridge_upstream_copy_fault
                legacy.argtypes, legacy.restype = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32], ctypes.c_int
                output = ctypes.create_string_buffer(PAGE_FAULT_SIZE)
                assert legacy(channel._memory.base_address() + start, output, PAGE_FAULT_SIZE) == 1
                channel._memory.write(start + 32, (257).to_bytes(4, "little"))
                try:
                    channel.read_page_faults()
                except ValueError:
                    pass
                else:
                    raise RuntimeError("Corrupt fault record was accepted")
                assert channel._memory.read_u8(start) == 2 and first[0].reason == "failure"
            result.update(batch_fault_reads=True, retained_faults=True, legacy_fault_entry=True, corrupt_fault_rejected=True)
            service = subprocess.run(
                ("/bin/launchctl", "print", f"gui/{os.getuid()}/io.nexuswebui.framebroker.v1"),
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            import re

            match = re.search(r"^\s*pid = (\d+)", service, re.M)
            if match is None:
                raise RuntimeError("Frame broker has no running process")
            broker_pid = int(match.group(1))
            broker = macos_process_executable(broker_pid)
            if (
                not broker
                or Path(broker).resolve() != (Path(config["app"]) / "Contents/MacOS/NexusWebUIFrameBroker").resolve()
            ):
                raise RuntimeError(f"Frame broker does not match selected application: {broker}")
            temporary = Path(bpy.app.tempdir).resolve()
            if not temporary.is_relative_to(Path(config["temporary_root"]).resolve()):
                raise RuntimeError("Blender temporary files escaped installation confirmation isolation")
            result.update(
                helper_pid=helper.pid,
                helper_path=actual,
                bridge_path=str(bridge),
                broker_pid=broker_pid,
                broker_path=broker,
                first_frame=True,
                temporary_path=str(temporary),
                temporary_files_isolated=True,
            )
    except Exception:
        result = {"ok": False, "error": traceback.format_exc()}
    finally:
        for action in ((plugin.dispose,) if plugin is not None else ()) + (stop_helper, nexus_web.unregister_provider):
            try:
                action()
            except Exception:
                result = {"ok": False, "error": traceback.format_exc()}
        Path(config["result"]).write_text(json.dumps(result, indent=2))
        bpy.ops.wm.quit_blender()
    return None


def tick():
    global plugin
    try:
        if time.monotonic() - started > 35:
            return finish("startup or first frame timed out: " + repr(list_sessions()) + repr(get_draw_diagnostics()))
        if plugin is None:
            from nexus_web.provider import get_current_provider

            if get_current_provider() is None:
                return 0.1
            window = bpy.context.window_manager.windows[0]
            area = next(area for area in window.screen.areas if area.type == "VIEW_3D")
            region = next(region for region in area.regions if region.type == "WINDOW")
            plugin = nexus_web.bind("nexus.install.verify", root=Path(config["page"]).parent)
            with bpy.context.temp_override(window=window, area=area, region=region):
                result = plugin.open_window(
                    "verify",
                    web.window(web.local_app("verify.html"), size=web.window_size((400, 240)), title="安装验证"),
                )
            if not result.ok:
                raise RuntimeError(f"Verification window failed: {result}")
        diagnostics = get_draw_diagnostics()
        if any(item.fresh_frame_count > 0 for item in diagnostics.sessions):
            if not any(item.status.value == "running" for item in list_sessions()):
                return finish("First frame has no running session")
            return finish()
        return 0.1
    except Exception:
        return finish(traceback.format_exc())


bpy.app.timers.register(tick, first_interval=1.0)
"""


def _find_blender(repo: Path) -> Path:
    candidates = [path for path in Path("/Applications").glob("Blender*.app/Contents/MacOS/Blender") if path.is_file()]
    version = next((parent.name for parent in repo.parents if parent.parent.name == "Blender"), None)
    if version is not None:
        matching: list[Path] = []
        for path in candidates:
            with (path.parent.parent / "Info.plist").open("rb") as stream:
                value = plistlib.load(stream).get("CFBundleShortVersionString", "")
            if isinstance(value, str) and (value == version or value.startswith(version + ".")):
                matching.append(path)
        candidates = matching
    if len(candidates) != 1:
        raise PublicRuntimeInstallError("Cannot uniquely locate Blender for Mac installation confirmation.")
    return candidates[0]


def confirm_macos_runtime(app: Path, *, repo_root: Path | None = None, blender: Path | None = None) -> None:
    """Require an actual first frame and the selected program, bridge and broker paths."""
    if sys.platform != "darwin":
        raise PublicRuntimeInstallError("Mac runtime execution confirmation requires macOS.")
    repo = repo_root or Path(__file__).resolve().parents[3]
    blender = blender or _find_blender(repo)
    with tempfile.TemporaryDirectory(prefix="nexus-install-confirm-") as temporary:
        root = Path(temporary)
        temporary_root = root / "temporary"
        temporary_root.mkdir()
        for name in ("config", "scripts", "extensions"):
            (root / name).mkdir()
        script, config, result = root / "probe.py", root / "config.json", root / "result.json"
        script.write_text(_PROBE, encoding="utf-8")
        page = root / "verify.html"
        page.write_text(
            '<!doctype html><html><body style="background:#243447;color:white">Nexus installation verification</body></html>',
            encoding="utf-8",
        )
        config.write_text(
            json.dumps(
                {
                    "repo": str(repo),
                    "app": str(app),
                    "page": str(page),
                    "result": str(result),
                    "temporary_root": str(temporary_root),
                    "config_root": str(root / "config"),
                }
            )
        )
        environment = dict(os.environ)
        environment.update(
            BLENDER_USER_CONFIG=str(root / "config"),
            BLENDER_USER_SCRIPTS=str(root / "scripts"),
            BLENDER_USER_EXTENSIONS=str(root / "extensions"),
            TMPDIR=str(temporary_root),
        )
        environment[DATA_DIR_ENV_NAME] = str(root / "runtime-data")
        environment[CACHE_DIR_ENV_NAME] = str(root / "runtime-cache")
        command = (str(blender), "--factory-startup", "-noaudio", "--python", str(script), "--", str(config))
        with subprocess.Popen(
            command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True
        ) as process:
            try:
                stdout, stderr = process.communicate(timeout=55)
            except subprocess.TimeoutExpired as exc:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.communicate()
                _stop_probe_helpers(root / "runtime-data", process.pid, app)
                raise PublicRuntimeInstallError("Blender installation confirmation timed out.") from exc
        _stop_probe_helpers(root / "runtime-data", process.pid, app)
        if process.returncode or not result.is_file():
            raise PublicRuntimeInstallError("Blender installation confirmation failed: " + (stderr + stdout)[-4000:])
        payload: object = json.loads(result.read_text())
        if not is_object_mapping(payload) or payload.get("ok") is not True:
            raise PublicRuntimeInstallError(f"Mac runtime execution confirmation failed: {payload}")
        write_line("Mac runtime execution verified: " + json.dumps(payload, ensure_ascii=False))


def _stop_probe_helpers(data_root: Path, blender_pid: int, app: Path) -> None:
    stop_probe_helpers(data_root, blender_pid, app / "Contents/MacOS/NexusWebUIRuntime")
