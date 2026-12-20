"""Smoke-check the installed public Nexus UI Web runtime package.

INTENTIONAL_KEEP: standalone developer CLI for manual runtime diagnostics.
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

from nexus_web.native.platforms import current_native_bridge_platform  # noqa: E402
from nexus_web.runtime.availability.package import check_runtime_package  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)

    layout = current_native_bridge_platform()
    if layout is None:
        _write("No Nexus UI Web helper package rule exists for this platform.")
        return 2
    result = check_runtime_package(_WEB_ROOT, layout)
    _write(result.info.message)
    return 0 if result.info.status.value == "available" else 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["main"]
