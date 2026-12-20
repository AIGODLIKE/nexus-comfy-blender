# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Build or print the native macOS Nexus UI Web bridge command."""

from __future__ import annotations

import argparse
import ctypes
import json
import platform
import subprocess
import sys
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_repo_root_module = import_module("nexus_web.build_scripts._shared.repo" if __package__ else "_shared.repo")
_write = cast(Callable[[str], None], _repo_root_module.write_line)
_WEB_ROOT = cast(Path, _repo_root_module.WEB_ROOT)
_repo_root_module.ensure_repo_root_on_path()

from nexus_web.build_scripts.macos.build_inputs import (  # noqa: E402
    assert_macos_build_inputs_unchanged,
    freeze_macos_build_inputs,
    selected_macos_toolchain,
    write_macos_build_record,
)
from nexus_web.build_scripts.macos.build_proof import native_proof_file, write_native_build_proof  # noqa: E402

_SOURCE = _WEB_ROOT / "native" / "src" / "macos" / "nexus_web_bridge_macos.mm"
_PAGE_FAULT_SOURCE = _WEB_ROOT / "native" / "src" / "common" / "nexus_web_page_fault.c"
_GPU_SOURCE = _WEB_ROOT / "native" / "src" / "macos" / "nexus_web_bridge_macos_gpu.mm"
_FRAME_QUEUE_SOURCE = _WEB_ROOT / "native" / "src" / "macos" / "nexus_web_latest_mach_frame.cc"
_BROKER_CLIENT_SOURCE = _WEB_ROOT / "native" / "src" / "macos" / "nexus_web_frame_broker_client.mm"
_BROKER_RUNTIME_SOURCE = _WEB_ROOT / "native" / "src" / "macos" / "nexus_web_frame_broker_runtime.mm"
_PUBLIC_EXPORT_ATTRIBUTE = '-DNEXUS_WEB_BRIDGE_API=__attribute__((visibility("default")))'
_LOCAL_PATH_PREFIX_MAP_FLAGS = (
    f"-ffile-prefix-map={_WEB_ROOT.parent}=nexus-ui-web",
    f"-fdebug-prefix-map={_WEB_ROOT.parent}=nexus-ui-web",
    f"-fmacro-prefix-map={_WEB_ROOT.parent}=nexus-ui-web",
)


def _default_output() -> Path:
    return _WEB_ROOT / "bundles" / "macos" / "arm64" / "libnexus_web_bridge_macos_arm64.dylib"


def _build_command(output: Path) -> tuple[str, ...]:
    return (
        "clang++",
        "-std=c++17",
        "-fblocks",
        "-fexceptions",
        "-fno-objc-arc",
        "-fvisibility=hidden",
        *_LOCAL_PATH_PREFIX_MAP_FLAGS,
        _PUBLIC_EXPORT_ATTRIBUTE,
        "-Wall",
        "-Werror",
        "-Wextra",
        "-Wno-unused-parameter",
        "-mmacosx-version-min=13.0",
        "-dynamiclib",
        "-Wl,-install_name,@rpath/libnexus_web_bridge_macos_arm64.dylib",
        "-framework",
        "Foundation",
        "-framework",
        "IOSurface",
        "-framework",
        "Metal",
        "-framework",
        "CoreFoundation",
        str(_SOURCE),
        str(_GPU_SOURCE),
        str(_FRAME_QUEUE_SOURCE),
        str(_BROKER_CLIENT_SOURCE),
        str(_BROKER_RUNTIME_SOURCE),
        "-x",
        "c++",
        str(_PAGE_FAULT_SOURCE),
        "-o",
        str(output),
    )


def _validate_public_exports(output: Path) -> bool:
    from nexus_web.native.abi import NEXUS_WEB_BRIDGE_REQUIRED_SYMBOLS

    try:
        library = ctypes.CDLL(str(output))
    except OSError as exc:
        _write(f"Native bridge could not be loaded after build: {exc}")
        return False
    missing = tuple(symbol for symbol in NEXUS_WEB_BRIDGE_REQUIRED_SYMBOLS if not hasattr(library, symbol))
    if missing:
        _write(f"Native bridge is missing public exports: {', '.join(missing)}")
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(_default_output()), help="Output dylib path.")
    parser.add_argument("--run", action="store_true", help="Execute the compile command instead of printing it.")
    args = parser.parse_args(argv)

    if sys.platform != "darwin" or platform.machine().lower() not in {"arm64", "aarch64"}:
        _write("Native bridge build currently supports macOS arm64 only.")
        return 2
    output = Path(cast(str, args.output)).expanduser()
    command = _build_command(output)
    if not cast(bool, args.run):
        _write(" ".join(command))
        return 0
    try:
        from nexus_web.build_scripts.macos.bridge_delivery import BRIDGE_PROOF_FILENAME, write_bridge_delivery
        from nexus_web.build_scripts.macos.signing import require_signing_identity
        from nexus_web.native.abi import supported_bridge_abi
        from nexus_web.runtime.availability.package.file_operations import sha256_file

        signer = require_signing_identity()
        toolchain = selected_macos_toolchain()
        record = output.with_suffix(".build-inputs.json")
        produced = (
            output,
            record,
            native_proof_file(output),
            output.parent / BRIDGE_PROOF_FILENAME,
            output.parent / "bridge.json",
        )
        inputs = freeze_macos_build_inputs(
            _WEB_ROOT.parent, toolchain=toolchain, config="bridge", produced_outputs=produced
        )
        command = (str(toolchain.cxx), "-isysroot", str(toolchain.sdk), "-arch", "arm64", *command[1:])
        output.parent.mkdir(parents=True, exist_ok=True)
        completed = subprocess.run(command, check=False)
        if completed.returncode != 0:
            return int(completed.returncode)
        assert_macos_build_inputs_unchanged(_WEB_ROOT.parent, inputs, produced_outputs=produced)
        if not _validate_public_exports(output):
            return 1
        original = write_native_build_proof(
            path=native_proof_file(output),
            inputs=inputs,
            target="bridge",
            artifacts_root=output.parent,
            artifacts=(output,),
        )
        subprocess.run(("codesign", "--force", "--sign", signer, "--timestamp=none", str(output)), check=True)
        write_bridge_delivery(output, original, signer)
        manifest = {
            "schema_version": 1,
            "status": "ready",
            "platform": "macos",
            "arch": "arm64",
            "bridge_filename": output.name,
            "bridge_abi": supported_bridge_abi("macos", "arm64"),
            "sha256": sha256_file(output),
        }
        (output.parent / "bridge.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        write_macos_build_record(record, inputs, (output,))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        _write(f"macOS bridge build failed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main"]
