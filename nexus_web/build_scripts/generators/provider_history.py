"""Git baselines for the monotonic provider build identity (no numbering DB)."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from nexus_web.identity.build_validation import (
    BUILD_RECORD,
    LEGACY_GENERATION,
    LEGACY_RELEASE,
    BuildIdentity,
    BuildIdentityError,
    literal_assignments,
    parse_identity,
    version_parts,
)

_RECORD_PATH = f"nexus_web/{BUILD_RECORD}"


@dataclass(frozen=True)
class BuildBaseline:
    commit: str
    release: str
    generation: int
    identity: BuildIdentity | None


def _git(root: Path, *args: str) -> str:
    try:
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
    except OSError as exc:
        raise BuildIdentityError("Cannot read Git identity history.") from exc
    if result.returncode:
        raise BuildIdentityError(f"Cannot establish Git identity baseline: {' '.join(args)}: {result.stderr.strip()}")
    return result.stdout.strip()


def has_git(root: Path) -> bool:
    metadata = root / ".git"
    if not metadata.exists() and not metadata.is_symlink():
        return False
    top_level = _git(root, "rev-parse", "--show-toplevel")
    if Path(top_level).resolve() != root.resolve():
        raise BuildIdentityError("Git identity baseline belongs to a different source root.")
    return True


def _baseline(root: Path, commit: str) -> BuildBaseline:
    files = _git(root, "ls-tree", "-r", "--name-only", commit, "--", _RECORD_PATH).splitlines()
    if _RECORD_PATH in files:
        identity = parse_identity(_git(root, "show", f"{commit}:{_RECORD_PATH}").encode())
        return BuildBaseline(commit, identity.release_version, identity.generation, identity)
    # An absent record is migration only if this history has never held one.
    if _git(root, "log", "-1", "--format=%H", commit, "--", _RECORD_PATH):
        raise BuildIdentityError("Build record was deleted from history; initialization is forbidden.")
    values = literal_assignments(_git(root, "show", f"{commit}:nexus_web/provider/registry.py").encode())
    release = literal_assignments(_git(root, "show", f"{commit}:nexus_web/identity/_release_version.py").encode())
    generation = values.get("_COMPATIBILITY_GENERATION")
    version = release.get("WEB_VERSION_TEXT")
    if type(generation) is not int or generation != LEGACY_GENERATION or version_parts(version) != LEGACY_RELEASE:
        raise BuildIdentityError("Unrecognized pre-identity baseline; refusing to guess a generation.")
    return BuildBaseline(commit, str(version), LEGACY_GENERATION, None)


def history_baselines(root: Path, references: tuple[str, ...] = ()) -> tuple[BuildBaseline, ...]:
    if not has_git(root):
        if references:
            raise BuildIdentityError("Explicit history baselines require a Git working tree.")
        return ()
    if _git(root, "rev-parse", "--is-shallow-repository") != "false":
        raise BuildIdentityError("Shallow history cannot establish a trusted numbering baseline.")
    head = _git(root, "rev-parse", "--verify", "HEAD^{commit}")
    head_identity = _git(root, "ls-tree", "--name-only", head, "--", _RECORD_PATH)
    commits = [head]
    # Checking an already committed rewrite must never compare HEAD only with itself.
    if head_identity:
        commits.extend(_git(root, "show", "-s", "--format=%P", head).split())
    merge_file = Path(_git(root, "rev-parse", "--path-format=absolute", "--git-path", "MERGE_HEAD"))
    if merge_file.exists():
        commits.extend(merge_file.read_text().split())
    commits.extend(_git(root, "rev-parse", "--verify", f"{reference}^{{commit}}") for reference in references)
    return tuple(_baseline(root, commit) for commit in dict.fromkeys(commits))


def check_history(identity: BuildIdentity, baselines: tuple[BuildBaseline, ...]) -> None:
    for baseline in baselines:
        if version_parts(identity.release_version) < version_parts(baseline.release):
            raise BuildIdentityError(f"Framework release rollback relative to {baseline.commit}.")
        if identity.generation < baseline.generation:
            raise BuildIdentityError(f"Framework generation rollback relative to {baseline.commit}.")
        if identity.generation == baseline.generation and identity != baseline.identity:
            raise BuildIdentityError(
                f"Same generation changed identity relative to {baseline.commit}; issue a new number."
            )
