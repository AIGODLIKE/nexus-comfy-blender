"""Confirm the selected Windows runtime and bridge in a fresh isolated Blender."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

from nexus_web.build_scripts._shared.probe_cleanup import stop_probe_helpers
from nexus_web.build_scripts._shared.repo import write_line
from nexus_web.contracts.json import is_object_mapping
from nexus_web.identity.runtime import CACHE_DIR_ENV_NAME, CONFIG_DIR_ENV_NAME, DATA_DIR_ENV_NAME
from nexus_web.native.symbols.payload import read_pe_rsds
from nexus_web.runtime.availability.package.install_model import PublicRuntimeInstallError

_PROBE = r"""
import ctypes, importlib, json, sys, time, traceback
from pathlib import Path

config = json.loads(Path(sys.argv[-1]).read_text())
sys.path.insert(0, config["repo"])
bpy = importlib.import_module("bpy")
gpu = importlib.import_module("gpu")
if Path(bpy.utils.user_resource("CONFIG")).resolve() != Path(config["config_root"]).resolve():
    raise RuntimeError("Blender configuration escaped confirmation isolation")
if not Path(bpy.app.tempdir).resolve().is_relative_to(Path(config["temporary"]).resolve()):
    raise RuntimeError("Blender temporary files escaped confirmation isolation")
if not Path(bpy.app.binary_path).samefile(config["blender"]):
    raise RuntimeError("Unexpected Blender executable")
if gpu.platform.backend_type_get() != config["backend"]:
    raise RuntimeError("Requested GPU backend was not selected")
bpy.context.preferences.filepaths.use_auto_save_temporary_files = False
import nexus_web
from nexus_web import web
from nexus_web.native.symbols.payload import read_pe_rsds
from nexus_web.native.symbols.resolver import probe_windows_blender_symbol_resolution
from nexus_web.runtime.gateway.helper import get_helper_status, stop_helper
from nexus_web.runtime.gateway.sessions import list_sessions, dispatch_pointer_input, needs_lifecycle_draw_context
from nexus_web.runtime.gateway.manager_access import runtime
from nexus_web.runtime.input.protocol import WebPointerInputCommand, WebPointerInputCoordinates, WebPointerInputKind
from nexus_web.contracts.types import Point
from nexus_web.host.draw_loop import runtime as draw_loop

if read_pe_rsds(Path(bpy.app.binary_path)).key != config["identity"]:
    raise RuntimeError("Blender file identity changed")
nexus_web.register_provider()
plugin = None
phase_started = time.monotonic()
phase = "prepare"
session_id = None
samples = None
draw_error = None
reopened = False
report = {"backend": gpu.platform.backend_type_get(), "version": bpy.app.version_string, "identity": config["identity"]}
original_draw = draw_loop._draw_visible_sessions_with_blend


def measured_draw(*args, **kwargs):
    global samples, draw_error
    results = original_draw(*args, **kwargs)
    try:
        for sid, frame in results:
            if sid != session_id or not frame.ok or not frame.frame_sequence:
                continue
            x, y, w, h = frame.draw_rect
            vx, vy, vw, vh = gpu.state.viewport_get()
            framebuffer = gpu.state.active_framebuffer_get()
            points = [(vx + x + int(w * ratio), vy + y + h // 2) for ratio in (.125, .375, .625, .875)]
            if any(not (vx <= px < vx + vw and vy <= py < vy + vh) for px, py in points):
                raise RuntimeError("Color samples escaped the actual draw viewport")
            colors = [list(framebuffer.read_color(px, py, 1, 1, 4, 0, "UBYTE").to_list()[0][0]) for px, py in points]
            expected = ((255,0,0), (0,255,0), (0,0,255), (255,255,255))
            if all(all(abs(pixel[channel] - target[channel]) <= 24 for channel in range(3)) and pixel[3] >= 240
                   for pixel, target in zip(colors, expected)):
                samples = colors
    except Exception:
        draw_error = traceback.format_exc()
    return results


draw_loop._draw_visible_sessions_with_blend = measured_draw


def loaded_paths():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
    kernel.OpenProcess.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel.QueryFullProcessImageNameW.argtypes = (ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32))
    helper = get_helper_status()
    if not helper.pid:
        raise RuntimeError("Runtime has no live process")
    handle = kernel.OpenProcess(0x1000, 0, helper.pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.c_uint32(len(buffer))
    try:
        if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
            raise ctypes.WinError(ctypes.get_last_error())
        executable = Path(buffer.value)
    finally:
        kernel.CloseHandle(handle)
    kernel.GetModuleHandleW.argtypes, kernel.GetModuleHandleW.restype = (ctypes.c_wchar_p,), ctypes.c_void_p
    kernel.GetModuleFileNameW.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32)
    module = kernel.GetModuleHandleW("nexus_web_bridge_windows_x64.dll")
    if not module or not kernel.GetModuleFileNameW(module, buffer, len(buffer)):
        raise RuntimeError("Candidate bridge is not loaded")
    bridge = Path(buffer.value)
    if not executable.samefile(Path(config["runtime"]) / "NexusWebUIRuntime.exe"):
        raise RuntimeError("A different runtime was loaded")
    if not bridge.samefile(Path(config["repo"]) / "nexus_web/bundles/windows/x64/nexus_web_bridge_windows_x64.dll"):
        raise RuntimeError("A different bridge was loaded")
    return {"helper_pid": helper.pid, "helper_path": str(executable), "bridge_path": str(bridge)}


def finish(error=None):
    result = dict(report, ok=error is None, error=error)
    draw_loop._draw_visible_sessions_with_blend = original_draw
    for action in ((plugin.dispose,) if plugin is not None else ()) + (stop_helper, nexus_web.unregister_provider):
        try:
            action()
        except Exception:
            result.update(ok=False, error=traceback.format_exc())
    Path(config["result"]).write_text(json.dumps(result, indent=2))
    bpy.ops.wm.quit_blender()
    return None


def advance(next_phase):
    global phase, phase_started
    phase, phase_started = next_phase, time.monotonic()


def send(kind):
    session = next(item for item in list_sessions() if item.session_id == session_id)
    x, y = session.css_viewport_size.width / 2, session.css_viewport_size.height / 2
    point = Point(x=x, y=y)
    dispatch_pointer_input(session_id, WebPointerInputCommand(
        kind=kind, coordinates=WebPointerInputCoordinates(local=point, cef=point, css=point, device=point),
        button=1, buttons=1 if kind == WebPointerInputKind.DOWN else 0, delivery_barrier=True))


def tick():
    global plugin, session_id, samples, reopened
    try:
        if time.monotonic() - phase_started > (90 if phase == "prepare" else 30):
            return finish("Phase timed out: " + phase + "; " + repr(list_sessions()) + "; pixels=" + repr(samples))
        if draw_error:
            return finish(draw_error)
        if phase == "prepare":
            from nexus_web.provider import get_current_provider
            if get_current_provider() is None:
                return 0.1
            resolution = probe_windows_blender_symbol_resolution(Path(config["repo"]) / "nexus_web")
            report.setdefault("initial_symbol_status", resolution.status.value)
            if resolution.status.value == "failed":
                return finish(repr(resolution))
            if resolution.status.value == "in_progress":
                return 0.1
            report["symbol_source"] = resolution.source
            if config["expect_cache_hit"] and resolution.source != "cache":
                return finish("Warm startup did not reuse the symbol cache")
            plugin = nexus_web.bind("nexus.install.verify", root=Path(config["page"]).parent)
            advance("open")
        if phase == "open":
            window = bpy.context.window_manager.windows[0]
            area = next(area for area in window.screen.areas if area.type == "VIEW_3D")
            region = next(region for region in area.regions if region.type == "WINDOW")
            with bpy.context.temp_override(window=window, area=area, region=region):
                result = plugin.open_window("verify", web.window(web.local_app("verify.html"), size=web.window_size((400,240)), title="安装验证"))
            if not result.ok:
                return finish(repr(result))
            own = [s for s in list_sessions() if s.plugin_id == plugin.plugin_id and s.client_key == plugin.client_key and s.status.value not in {"closed", "error"}]
            if len(own) != 1:
                return finish("Confirmation session is not unique")
            session_id, samples = own[0].session_id, None
            advance("pixels")
        if phase == "pixels" and samples is not None and any(s.session_id == session_id and s.title == "input-ready" for s in list_sessions()):
            report.update(loaded_paths(), first_frame=True, colors=samples)
            if reopened:
                report["reopened"] = True
                plugin.close_window("verify")
                advance("shutdown")
            else:
                send(WebPointerInputKind.DOWN)
                advance("down")
        elif phase == "down" and any(s.session_id == session_id and s.title == "input-down" for s in list_sessions()):
            send(WebPointerInputKind.UP)
            advance("up")
        elif phase == "up" and any(s.session_id == session_id and s.title == "input-up" for s in list_sessions()):
            report["input_acknowledged"] = True
            plugin.close_window("verify")
            advance("closed")
        elif phase in ("closed", "shutdown"):
            for window in bpy.context.window_manager.windows:
                for area in window.screen.areas:
                    area.tag_redraw()
            if runtime().session_summary().occupied_slots == 0 and not needs_lifecycle_draw_context():
                if phase == "shutdown":
                    report.update(slots_released=True, temporary_files_isolated=True)
                    return finish()
                reopened = True
                advance("open")
        return 0.1
    except Exception:
        return finish(traceback.format_exc())


bpy.app.timers.register(tick, first_interval=1.0)

"""


def confirm_windows_runtime(
    runtime: Path,
    *,
    repo_root: Path,
    blender: Path | None = None,
    backend: str = "VULKAN",
    symbol_cache: Path | None = None,
    expect_cache_hit: bool = False,
    report_path: Path | None = None,
) -> None:
    """Require an actual first frame, exact loaded paths and normal cleanup."""
    if backend not in {"VULKAN", "OPENGL"}:
        raise PublicRuntimeInstallError("Unsupported confirmation GPU backend.")
    if os.name != "nt":
        raise PublicRuntimeInstallError("Windows execution confirmation requires Windows.")
    if blender is None:
        blender = next(
            (path / "blender.exe" for path in (repo_root, *repo_root.parents) if (path / "blender.exe").is_file()), None
        )
    if blender is None:
        raise PublicRuntimeInstallError("Cannot locate Blender for Windows installation confirmation.")
    with tempfile.TemporaryDirectory(prefix="nexus-install-confirm-") as directory:
        root = Path(directory)
        temporary = root / "temporary"
        temporary.mkdir()
        for name in ("config", "scripts", "extensions"):
            (root / name).mkdir()
        script, config, result = _prepare_confirmation(root, runtime, repo_root, blender, backend, expect_cache_hit)
        environment = dict(os.environ)
        environment.update(
            BLENDER_USER_CONFIG=str(root / "config"),
            BLENDER_USER_SCRIPTS=str(root / "scripts"),
            BLENDER_USER_EXTENSIONS=str(root / "extensions"),
            TEMP=str(temporary),
            TMP=str(temporary),
        )
        environment[CONFIG_DIR_ENV_NAME] = str(root / "runtime-config")
        environment["NEXUS_BLENDER_SYMBOL_CACHE_DIR"] = str(symbol_cache or root / "symbols")
        environment[DATA_DIR_ENV_NAME] = str(root / "runtime-data")
        environment[CACHE_DIR_ENV_NAME] = str(root / "runtime-cache")
        for key in (CONFIG_DIR_ENV_NAME, DATA_DIR_ENV_NAME, CACHE_DIR_ENV_NAME, "NEXUS_BLENDER_SYMBOL_CACHE_DIR"):
            Path(environment[key]).mkdir(parents=True, exist_ok=True)
        command = (
            str(blender),
            "--factory-startup",
            "--gpu-backend",
            backend.lower(),
            "-noaudio",
            "--python",
            str(script),
            "--",
            str(config),
        )
        with subprocess.Popen(
            command,
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        ) as process:
            try:
                stdout, stderr = process.communicate(timeout=300)
            except subprocess.TimeoutExpired as exc:
                process.kill()
                process.communicate()
                _stop_probe_helpers(root / "runtime-data", process.pid, runtime)
                raise PublicRuntimeInstallError("Blender installation confirmation timed out.") from exc
        _stop_probe_helpers(root / "runtime-data", process.pid, runtime)
        _write_probe_report(report_path, result, stdout, stderr)
        if process.returncode or not result.is_file():
            raise PublicRuntimeInstallError("Blender installation confirmation failed: " + (stderr + stdout)[-4000:])
        payload: object = json.loads(result.read_text())
        if not is_object_mapping(payload) or payload.get("ok") is not True:
            raise PublicRuntimeInstallError(f"Windows runtime execution confirmation failed: {payload}")
        write_line("Windows runtime execution verified: " + json.dumps(payload, ensure_ascii=False))


def _write_probe_report(report_path: Path | None, result: Path, stdout: str, stderr: str) -> None:
    if report_path is None:
        return
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.with_suffix(".log").write_text(stdout + stderr, encoding="utf-8")
    if result.is_file():
        report_path.write_text(result.read_text(), encoding="utf-8")


def _prepare_confirmation(
    root: Path, runtime: Path, repo_root: Path, blender: Path, backend: str, expect_cache_hit: bool
) -> tuple[Path, Path, Path]:
    script, config, result = root / "probe.py", root / "config.json", root / "result.json"
    script.write_text(_PROBE, encoding="utf-8")
    page = root / "verify.html"
    page.write_text(
        "<!doctype html><title>ready</title><style>html,body{margin:0;width:100%;height:100%;overflow:hidden}"
        "body{display:flex}i{width:25%;height:100%}</style>"
        '<body><i style="background:#f00"></i><i style="background:#0f0"></i>'
        '<i style="background:#00f"></i><i style="background:#fff"></i>'
        '<script src="./verify.js"></script>',
        encoding="utf-8",
    )
    (root / "verify.js").write_text(
        'addEventListener("mousedown",()=>document.title="input-down");'
        'addEventListener("mouseup",()=>document.title="input-up");'
        'document.title="input-ready";',
        encoding="utf-8",
    )
    config.write_text(
        json.dumps(
            {
                "repo": str(repo_root),
                "blender": str(blender),
                "backend": backend,
                "identity": read_pe_rsds(blender).key,
                "expect_cache_hit": expect_cache_hit,
                "runtime": str(runtime),
                "page": str(page),
                "result": str(result),
                "temporary": str(root / "temporary"),
                "config_root": str(root / "config"),
            }
        )
    )
    return script, config, result


def _stop_probe_helpers(data_root: Path, blender_pid: int, runtime: Path) -> None:
    stop_probe_helpers(data_root, blender_pid, runtime / "NexusWebUIRuntime.exe")
