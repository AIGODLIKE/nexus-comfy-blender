# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-License-Identifier: Apache-2.0

"""Build or print the native macOS Nexus UI Web frame broker command."""

from __future__ import annotations

import argparse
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

_SOURCE = _WEB_ROOT / "native" / "src" / "macos" / "nexus_web_frame_broker.mm"
_AUTHORIZATION_SOURCE = _WEB_ROOT / "native" / "src" / "macos" / "nexus_web_frame_broker_authorization.mm"
_BROKER_OUTPUT_NAME = "NexusWebUIFrameBroker"
_MACOS_DEPLOYMENT_TARGET = "13.0"
_LOCAL_PATH_PREFIX_MAP_FLAGS = (
    f"-ffile-prefix-map={_WEB_ROOT.parent}=nexus-ui-web",
    f"-fdebug-prefix-map={_WEB_ROOT.parent}=nexus-ui-web",
    f"-fmacro-prefix-map={_WEB_ROOT.parent}=nexus-ui-web",
)


def _default_output() -> Path:
    return _WEB_ROOT.parent / ".cache" / "native_compile" / "macos" / "broker" / _BROKER_OUTPUT_NAME


def _build_command(output: Path) -> tuple[str, ...]:
    return (
        "clang++",
        "-std=c++17",
        "-fblocks",
        "-fexceptions",
        "-fno-objc-arc",
        "-fvisibility=hidden",
        *_LOCAL_PATH_PREFIX_MAP_FLAGS,
        "-Wall",
        "-Werror",
        "-Wextra",
        "-Wno-unused-parameter",
        f"-mmacosx-version-min={_MACOS_DEPLOYMENT_TARGET}",
        "-framework",
        "CoreFoundation",
        "-framework",
        "Security",
        str(_SOURCE),
        str(_AUTHORIZATION_SOURCE),
        "-o",
        str(output),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default=str(_default_output()), help="Output broker executable path.")
    parser.add_argument("--run", action="store_true", help="Execute the compile command instead of printing it.")
    args = parser.parse_args(argv)

    if sys.platform != "darwin" or platform.machine().lower() not in {"arm64", "aarch64"}:
        _write("Frame broker build currently supports macOS arm64 only.")
        return 2
    output = Path(cast(str, args.output)).expanduser()
    command = _build_command(output)
    if not cast(bool, args.run):
        _write(" ".join(command))
        return 0
    try:
        toolchain = selected_macos_toolchain()
        record = output.with_suffix(".build-inputs.json")
        produced = (output, record, native_proof_file(output))
        inputs = freeze_macos_build_inputs(
            _WEB_ROOT.parent, toolchain=toolchain, config="broker", produced_outputs=produced
        )
        command = (str(toolchain.cxx), "-isysroot", str(toolchain.sdk), "-arch", "arm64", *command[1:])
        output.parent.mkdir(parents=True, exist_ok=True)
        completed = subprocess.run(command, check=False)
        if completed.returncode != 0:
            return int(completed.returncode)
        assert_macos_build_inputs_unchanged(_WEB_ROOT.parent, inputs, produced_outputs=produced)
        write_native_build_proof(
            path=native_proof_file(output),
            inputs=inputs,
            target="broker",
            artifacts_root=output.parent,
            artifacts=(output,),
        )
        write_macos_build_record(record, inputs, (output,))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        _write(f"macOS frame broker build failed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main"]
