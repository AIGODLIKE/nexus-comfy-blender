"""Shared skeleton for the per-platform native compile verification scripts.

Both platform ``verify_native_compile`` commands drive
the same flow: validate a sandboxed cache root, optionally clean it, then run an
ordered list of compile steps, returning on the first failure. Only environment
probing and step definitions are platform specific; everything here is shared.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .repo import REPO_ROOT
from .repo import write_line as _write_line


@dataclass(frozen=True)
class CompileStep:
    name: str
    command: tuple[str, ...]
    expected_outputs: tuple[Path, ...]


def require_cache_root(cache_root: Path, *, default_cache_root: Path) -> None:
    """Refuse any cache root that escapes the platform's default cache directory.

    This is the safety guard that keeps ``--clean`` from ever ``rmtree``-ing a
    directory outside the dedicated compile cache, so it must stay strict.
    """

    resolved_cache_root = cache_root.resolve(strict=False)
    resolved_default_root = default_cache_root.resolve(strict=False)
    if resolved_cache_root != resolved_default_root and not resolved_cache_root.is_relative_to(resolved_default_root):
        raise ValueError(f"Cache root must stay under {resolved_default_root}: {cache_root}")


def validate_cache_root(cache_root: Path, *, default_cache_root: Path) -> int:
    try:
        require_cache_root(cache_root, default_cache_root=default_cache_root)
    except ValueError as exc:
        _write_line(str(exc))
        return 2
    return 0


def clean_cache_root(cache_root: Path, *, default_cache_root: Path) -> None:
    require_cache_root(cache_root, default_cache_root=default_cache_root)
    if cache_root.exists():
        shutil.rmtree(cache_root)


def run_step(step: CompileStep, *, label: str, reason_prefix: str) -> int:
    _write_line(f"[{label}] {step.name}")
    completed = subprocess.run(step.command, cwd=REPO_ROOT, check=False)
    if completed.returncode != 0:
        _write_line(f"{reason_prefix}{step.name} failed with exit code {completed.returncode}.")
        return 1
    missing_outputs = tuple(path for path in step.expected_outputs if not path.exists())
    if missing_outputs:
        _write_line(f"{reason_prefix}{step.name} did not produce expected output:")
        for path in missing_outputs:
            _write_line(f"- {path}")
        return 3
    return 0


def run_steps(steps: tuple[CompileStep, ...], *, label: str, reason_prefix: str) -> int:
    for step in steps:
        step_status = run_step(step, label=label, reason_prefix=reason_prefix)
        if step_status != 0:
            return step_status
    _write_line(f"[{label}] 通过")
    return 0


__all__ = [
    "CompileStep",
    "REPO_ROOT",
    "clean_cache_root",
    "require_cache_root",
    "run_step",
    "run_steps",
    "validate_cache_root",
]
