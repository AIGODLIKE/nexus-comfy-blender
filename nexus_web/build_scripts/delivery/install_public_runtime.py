"""Install a built runtime package into the public user-level runtime store."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from typing import cast

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

_repo_root_module = import_module("nexus_web.build_scripts._shared.repo" if __package__ else "_shared.repo")
_ensure_repo_root_on_path = cast(Callable[[], Path], _repo_root_module.ensure_repo_root_on_path)
_ensure_repo_root_on_path()

from nexus_web.runtime.availability.package.install import (  # noqa: E402
    PublicRuntimeInstallHooks,
    install_public_runtime_package,
    native_layout_for_public_runtime,
    public_runtime_layout,
    validate_staged_public_runtime_package,
)
from nexus_web.runtime.availability.package.install_model import PublicRuntimeInstallError  # noqa: E402
from nexus_web.runtime.availability.package.origin import write_development_runtime_origin  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", choices=("macos", "windows"), required=True)
    parser.add_argument("--arch", choices=("arm64", "x64"), required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--runtime-version", default="local")
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)

    try:
        native_layout = native_layout_for_public_runtime(str(args.platform), str(args.arch))
        layout = public_runtime_layout(native_layout.platform_name, native_layout.arch)
        result = install_public_runtime_package(
            layout=layout,
            source_package_root=Path(str(args.source)).expanduser(),
            runtime_version=str(args.runtime_version),
            hooks=PublicRuntimeInstallHooks(
                validate_staged_package=lambda package_root: validate_staged_public_runtime_package(
                    native_layout=native_layout,
                    package_root=package_root,
                ),
                prepare_version_metadata=lambda version_dir: write_development_runtime_origin(
                    layout,
                    package_id=version_dir.name,
                ),
            ),
        )
    except (OSError, ValueError, PublicRuntimeInstallError) as exc:
        sys.stderr.write(str(exc) + "\n")
        return 1
    sys.stdout.write(f"Installed public runtime package: {result.package_root}\n")
    sys.stdout.write(f"Updated current pointer: {result.current_pointer_path}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "main",
]
