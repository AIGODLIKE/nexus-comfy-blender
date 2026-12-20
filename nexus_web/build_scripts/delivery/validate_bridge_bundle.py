"""Validate a Nexus UI Web native bridge bundle before packaging.

INTENTIONAL_KEEP: standalone developer CLI for manual package preparation.
"""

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
_ensure_repo_root_on_path = cast(Callable[[], None], _repo_root_module.ensure_repo_root_on_path)
_write = cast(Callable[[str], None], _repo_root_module.write_line)
_WEB_ROOT = cast(Path, _repo_root_module.WEB_ROOT)
_ensure_repo_root_on_path()

from nexus_web.native.abi import BRIDGE_MANIFEST_FILENAME, BridgeManifestError, load_bridge_manifest  # noqa: E402
from nexus_web.native.platforms import bridge_bundle_root, current_native_bridge_platform  # noqa: E402
from nexus_web.runtime.availability.package.file_operations import sha256_file  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--web-root", default=str(_WEB_ROOT), help="Path to the web package root.")
    args = parser.parse_args(argv)

    layout = current_native_bridge_platform()
    if layout is None:
        _write("No native bridge bundle layout exists for this platform.")
        return 2
    bundle_root = bridge_bundle_root(Path(cast(str, args.web_root)).expanduser(), layout)
    manifest_path = bundle_root / BRIDGE_MANIFEST_FILENAME
    try:
        manifest = load_bridge_manifest(manifest_path)
    except BridgeManifestError as exc:
        _write(f"Native bridge manifest is invalid: {exc}")
        return 1
    if manifest.status != "ready":
        _write(f"Native bridge manifest is {manifest.status}; no ready bundle to prepare.")
        return 2
    bridge_path = bundle_root / manifest.bridge_filename
    if not bridge_path.is_file():
        _write(f"Native bridge file is missing: {bridge_path}")
        return 1
    if manifest.sha256 and sha256_file(bridge_path) != manifest.sha256:
        _write(f"Native bridge sha256 mismatch: {bridge_path}")
        return 1
    try:
        if layout.platform_name == "macos":
            from nexus_web.build_scripts.macos.bridge_delivery import validate_bridge_delivery

            validate_bridge_delivery(bridge_path, repo_root=Path(args.web_root).expanduser().resolve().parent)
        else:
            from nexus_web.build_scripts.windows.bridge_build_proof import (
                validate_bridge_delivery as validate_windows_bridge,
            )

            validate_windows_bridge(bridge_path, repo_root=Path(args.web_root).expanduser().resolve().parent)
    except (OSError, ValueError) as exc:
        _write(f"Native bridge provenance is invalid: {exc}")
        return 1
    _write(f"Native bridge bundle is ready: {bridge_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main"]
