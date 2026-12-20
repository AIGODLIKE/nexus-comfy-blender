"""Gate checks for the pure-Zig resolver: pinned toolchain identity,
`zig fmt --check`, host unit tests, and generated-target reconciliation.

Runs the pinned repo-local Zig without any MSVC/Windows SDK involvement.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[3]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from nexus_web.build_scripts._shared.repo import write_line as _write  # noqa: E402
from nexus_web.build_scripts.windows.zig_resolver_build import (  # noqa: E402
    ResolverBuildError,
    _load_toolchain,
    _verify_vendored_zydis,
    _verify_zig_identity,
    _zig_exe,
)

_ZIG_PROJECT_ROOT = _REPO_ROOT / "nexus_web" / "native" / "symbols" / "blender_pdb_resolver" / "zig"


def _run(
    label: str,
    command: list[str],
    *,
    timeout_seconds: int,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> int:
    try:
        proc = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        _write(f"未验证原因: {label} could not complete: {exc}")
        return 2
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip()
        _write(f"未验证原因: {label} failed:\n{detail[-3000:]}")
        return 2
    _write(f"[zig-resolver-checks] {label}: ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    if (
        _run(
            "generated targets reconciliation",
            [sys.executable, str(_ZIG_PROJECT_ROOT / "tools" / "generate_targets.py"), "--check"],
            timeout_seconds=120,
        )
        != 0
    ):
        return 2
    try:
        toolchain = _load_toolchain()
        zig = _zig_exe(toolchain)
        _verify_zig_identity(zig, toolchain)
        _verify_vendored_zydis(toolchain)
    except ResolverBuildError as exc:
        _write(f"未验证原因: {exc}")
        return 2
    _write("[zig-resolver-checks] toolchain identity: ok")

    if (
        _run(
            "zig fmt --check",
            [str(zig), "fmt", "--check", "src", "build.zig"],
            timeout_seconds=300,
            cwd=_ZIG_PROJECT_ROOT,
        )
        != 0
    ):
        return 2

    cache_root = _REPO_ROOT / ".cache" / "zig-resolver-checks"
    env = dict(os.environ)
    env["ZIG_GLOBAL_CACHE_DIR"] = str(cache_root / "zig-global")
    env["ZIG_LOCAL_CACHE_DIR"] = str(cache_root / "zig-local")
    if (
        _run(
            "zig host unit tests",
            [str(zig), "build", "test"],
            timeout_seconds=1800,
            cwd=_ZIG_PROJECT_ROOT,
            env=env,
        )
        != 0
    ):
        return 2

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
