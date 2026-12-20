"""Fetch the pinned CEF package declared by ``nexus_web/cef/cef_version.toml``.

INTENTIONAL_KEEP: standalone developer CLI invoked manually when preparing CEF.
"""

from __future__ import annotations

import argparse
import hashlib
import platform
import sys
import tempfile
from collections.abc import Callable
from http.client import HTTPException
from importlib import import_module
from pathlib import Path
from typing import cast
from urllib.request import urlopen

_repo_root_module = import_module("nexus_web.build_scripts._shared.repo" if __package__ else "_shared.repo")
_ensure_repo_root_on_path = cast(Callable[[], None], _repo_root_module.ensure_repo_root_on_path)
_write = cast(Callable[[str], None], _repo_root_module.write_line)
_ensure_repo_root_on_path()

from nexus_web.cef.version_config import CefVersionConfigError, load_cef_build_config  # noqa: E402


def _platform_key() -> str:
    machine = platform.machine().lower()
    if sys.platform == "darwin" and machine in {"arm64", "aarch64"}:
        return "macos.arm64"
    if sys.platform.startswith("win") and machine in {"amd64", "x86_64"}:
        return "windows.x64"
    return ""


def _download(url: str, target: Path) -> str:
    digest = hashlib.sha256()
    with urlopen(url) as response, target.open("wb") as output:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            output.write(chunk)
    return digest.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--platform", default=_platform_key(), help="Config key such as macos.arm64 or windows.x64.")
    parser.add_argument("--output", required=True, help="Archive path to write.")
    args = parser.parse_args(argv)

    platform_key = cast(str, args.platform)
    output_path = cast(str, args.output)
    if not platform_key:
        machine = platform.machine().lower()
        if sys.platform == "darwin" and machine in {"amd64", "x86_64"}:
            _write(
                "Intel Macs and other macOS x86_64 environments are not supported by the current Nexus UI Web runtime. "
                "No CEF archive was downloaded. Pass --platform only for intentional cross-downloads."
            )
        else:
            _write(
                f"Unsupported host architecture {sys.platform!r}/{machine!r}: "
                "automatic CEF downloads support macOS arm64 and Windows x64 only. "
                "No CEF archive was downloaded. Pass --platform only for intentional cross-downloads."
            )
        return 2
    try:
        config = load_cef_build_config(platform_key)
    except CefVersionConfigError as exc:
        _write(str(exc))
        return 2

    target = Path(output_path).expanduser()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix=".cef-download-") as directory:
            candidate = Path(directory) / "archive"
            actual_sha = _download(config.download_url, candidate)
            if actual_sha != config.sha256:
                _write(f"CEF archive sha256 mismatch: expected {config.sha256}, got {actual_sha}.")
                return 1
            candidate.replace(target)
    except (OSError, HTTPException) as exc:
        _write(f"Could not fetch CEF archive: {exc}")
        return 1
    _write(f"Fetched CEF archive for {platform_key}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main"]
