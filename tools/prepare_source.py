# SPDX-FileCopyrightText: 2026 ACGGIT
# SPDX-FileCopyrightText: 2026 sunkanwei
# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
from pathlib import Path

from check_release import ROOT, controlled_files, release_errors


def _copy_normalized(source: Path, target: Path, destination: Path) -> None:
    rel = target.relative_to(destination)
    cursor = destination
    for part in rel.parts[:-1]:
        cursor = cursor / part
        if cursor.is_symlink() or cursor.is_file():
            cursor.unlink()
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_symlink():
        target.unlink()
    elif target.is_dir():
        shutil.rmtree(target)
    elif target.exists():
        os.chmod(target, 0o644)
    shutil.copy2(source, target)
    mode = 0o755 if (source.stat().st_mode & 0o111) else 0o644
    os.chmod(target, mode)


def _prune_stale(destination: Path, expected: set[str]) -> None:
    for path in sorted(destination.rglob("*"), reverse=True):
        rel = path.relative_to(destination)
        if ".git" in rel.parts:
            continue
        if path.is_symlink() or path.is_file():
            if rel.as_posix() not in expected:
                path.unlink()
        elif path.is_dir():
            try:
                path.rmdir()
            except OSError:
                pass


def prepare(root: Path, destination: Path, *, sync: bool = False) -> None:
    root, destination = root.resolve(), destination.absolute()
    dest_resolved = destination.resolve()
    if dest_resolved == root or dest_resolved.is_relative_to(root) or root.is_relative_to(dest_resolved):
        raise ValueError("Source destination must not overlap the source repository")
    if sync:
        if destination.is_symlink() or not destination.is_dir():
            raise ValueError("Sync destination must be an existing directory")
    elif destination.exists() or destination.is_symlink():
        raise ValueError("Source destination must not already exist")
    names = controlled_files(root)
    errors = release_errors(root, names)
    if errors:
        raise ValueError("\n".join(errors))
    if not sync:
        destination.mkdir(parents=True)
    try:
        for name in names:
            _copy_normalized(root / name, destination / name, destination)
        if sync:
            _prune_stale(destination, set(names))
        errors = release_errors(destination, names)
        if errors:
            raise ValueError("\n".join(errors))
    except BaseException:
        if not sync:
            shutil.rmtree(destination)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Prepare or sync a history-free local source copy; never uploads or changes the original repository"
    )
    parser.add_argument("destination", type=Path)
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Mirror controlled files into an existing directory, preserving .git/ and removing stale files",
    )
    args = parser.parse_args()
    if subprocess.check_output(["git", "-C", str(ROOT), "status", "--porcelain"]):
        raise SystemExit("Commit the reviewed source before preparing its public copy")
    prepare(ROOT, args.destination, sync=args.sync)
    verb = "Synced" if args.sync else "Prepared"
    print(f"{verb} an audited local source copy. No history, remotes or uploads were copied.")


if __name__ == "__main__":
    main()
