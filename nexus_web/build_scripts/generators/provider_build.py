"""Check or atomically generate the framework build identity."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
import tomllib
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from nexus_web.build_scripts.generators.provider_history import check_history, history_baselines
from nexus_web.build_scripts.generators.release_version import ReleaseVersionError, assert_release_version_current
from nexus_web.identity.build_validation import (
    BUILD_FORMAT,
    BUILD_RECORD,
    BuildIdentity,
    BuildIdentityError,
    check_delivery,
    content_fingerprint,
    framework_paths,
    identity_text,
    parse_identity,
    read_delivery_file,
    version_parts,
)

_ROOT = Path(__file__).resolve().parents[3]


def check_build(root: Path = _ROOT, references: tuple[str, ...] = ()) -> tuple[BuildIdentity, tuple[str, ...]]:
    assert_release_version_current(repo_root=root)
    paths = framework_paths(tomllib.loads((root / "blender_manifest.toml").read_text(encoding="utf-8")))
    identity = check_delivery(root / "nexus_web", paths)
    baselines = history_baselines(root, references)
    check_history(identity, baselines)
    return identity, tuple(baseline.commit for baseline in baselines)


def generate_build(root: Path = _ROOT, references: tuple[str, ...] = ()) -> BuildIdentity:
    # Exclusive creation serializes generators in this worktree, without changing sources.
    lock = root / ".provider-build.lock"
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise BuildIdentityError("Another identity generation is in progress in this worktree.") from exc
    try:
        os.close(descriptor)
        return _generate_locked(root, references)
    finally:
        lock.unlink()


def _generate_locked(root: Path, references: tuple[str, ...]) -> BuildIdentity:
    version = assert_release_version_current(repo_root=root)
    baselines = history_baselines(root, references)
    if not baselines:
        raise BuildIdentityError("Cannot issue a build number without a trusted Git baseline.")
    package = root / "nexus_web"
    record_path = package / BUILD_RECORD
    local = parse_identity(record_path.read_bytes()) if record_path.exists() else None
    if local is None and any(baseline.identity is not None for baseline in baselines):
        raise BuildIdentityError("Local build record is missing; restore it before generating.")
    releases = [baseline.release for baseline in baselines]
    if local is not None:
        releases.append(local.release_version)
    if any(version.parts < version_parts(release) for release in releases):
        raise BuildIdentityError("Cannot issue a build with a rolled-back framework release.")
    paths = framework_paths(tomllib.loads((root / "blender_manifest.toml").read_text(encoding="utf-8")))
    fingerprint = content_fingerprint(paths, lambda path: read_delivery_file(package, path))
    if local is not None and (local.fingerprint, local.release_version) == (fingerprint, version.text):
        try:
            check_history(local, baselines)
        except BuildIdentityError:
            pass  # A valid local record can still need a new number after merging branches.
        else:
            return local
    maximum = max([baseline.generation for baseline in baselines] + ([] if local is None else [local.generation]))
    identity = BuildIdentity(BUILD_FORMAT, version.text, maximum + 1, fingerprint)
    _write_identity(record_path, identity)
    return identity


def _write_identity(record_path: Path, identity: BuildIdentity) -> None:
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=record_path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            stream.write(identity_text(identity))
        os.replace(temporary, record_path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Read-only content and history verification.")
    parser.add_argument(
        "--baseline", action="append", default=[], help="Additional accepted/merge baseline commit; repeatable."
    )
    parser.add_argument("--root", type=Path, default=_ROOT)
    args = parser.parse_args(argv)
    try:
        if args.check:
            identity, commits = check_build(args.root, tuple(args.baseline))
            sys.stdout.write(
                f"Content identity verified: {identity.release_version} / {identity.generation} / {identity.fingerprint}\n"
            )
            sys.stdout.write(
                "History baselines: "
                + (", ".join(commits) if commits else "not verified (source archive, no Git)")
                + "\n"
            )
        else:
            identity = generate_build(args.root, tuple(args.baseline))
            sys.stdout.write(
                f"Build identity: {identity.release_version} / {identity.generation} / {identity.fingerprint}\n"
            )
    except (BuildIdentityError, ReleaseVersionError, OSError, ValueError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
