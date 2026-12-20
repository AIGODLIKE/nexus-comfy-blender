"""Validate one immutable Runtime manifest transition without publishing it."""

from __future__ import annotations

import argparse
import re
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

from nexus_web.runtime.availability.package.metadata import release_version_key  # noqa: E402
from nexus_web.runtime_downloader.transfer import RemoteArtifact, RuntimeManifest, parse_manifest_text  # noqa: E402
from nexus_web.runtime_downloader.update_model import (  # noqa: E402
    RuntimeCompatibilityIdentity,
    compatibility_identity,
    runtime_requirement,
)


class RuntimeManifestTransitionError(ValueError):
    """The candidate manifest would violate release ordering or immutability."""


def validate_manifest_transition(
    previous: RuntimeManifest,
    candidate: RuntimeManifest,
    *,
    allow_removed_streams: bool = False,
    retired_streams: frozenset[RuntimeCompatibilityIdentity] = frozenset(),
    history: RuntimeManifest | None = None,
) -> None:
    """Require a versioned candidate whose retained compatibility streams only move forward."""

    _validate_manifest_uniqueness(previous, label="previous")
    _validate_candidate(candidate)
    previous_by_key = {compatibility_identity(artifact): artifact for artifact in previous.packages}
    known_by_key = _validated_history(history, previous)
    candidate_by_key = {compatibility_identity(artifact): artifact for artifact in candidate.packages}
    known_artifacts = (*(() if history is None else history.packages), *previous.packages)
    previous_ids = {artifact.artifact_id for artifact in known_artifacts}
    previous_urls = {artifact.url for artifact in known_artifacts}
    removed = tuple(sorted(previous_by_key.keys() - candidate_by_key.keys(), key=repr))
    if not allow_removed_streams and set(removed) - retired_streams:
        raise RuntimeManifestTransitionError(f"candidate manifest removed compatibility streams: {removed!r}")
    for key, artifact in candidate_by_key.items():
        old = known_by_key.get(key)
        _validate_platform_release(artifact, known_artifacts, previous)
        if old is None:
            if artifact.runtime_revision != 1:
                raise RuntimeManifestTransitionError(
                    f"new compatibility stream must start at runtime_revision 1: {key!r}"
                )
            _reject_reused_previous_identity(artifact, previous_ids=previous_ids, previous_urls=previous_urls)
            continue
        schema = 2 if old.runtime_revision > 0 else previous.schema_version
        _validate_stream_transition(old, artifact, previous_schema=schema)
        if artifact.sha256 != old.sha256:
            _reject_reused_previous_identity(artifact, previous_ids=previous_ids, previous_urls=previous_urls)


def _validate_platform_release(
    candidate: RemoteArtifact, known: tuple[RemoteArtifact, ...], previous: RuntimeManifest
) -> None:
    reused = any(old.sha256 == candidate.sha256 for old in known)
    if reused and any(
        old.sha256 == candidate.sha256 and compatibility_identity(old) != compatibility_identity(candidate)
        for old in known
    ):
        raise RuntimeManifestTransitionError("the same ZIP cannot represent different build series")
    # Retained interfaces may legitimately keep their older package alongside a newer interface.
    compared = (
        tuple(old for old in previous.packages if runtime_requirement(old) == runtime_requirement(candidate))
        if reused
        else known
    )
    for old in compared:
        if old.sha256 == candidate.sha256:
            continue
        if (old.platform, old.arch) != (candidate.platform, candidate.arch) or old.runtime_release_version is None:
            continue
        release = candidate.runtime_release_version
        if release is None or release_version_key(release) <= release_version_key(old.runtime_release_version):
            raise RuntimeManifestTransitionError(
                "changed artifact must increase runtime_release_version across build series"
            )


def _validated_history(
    history: RuntimeManifest | None,
    previous: RuntimeManifest,
) -> dict[RuntimeCompatibilityIdentity, RemoteArtifact]:
    if history is None:
        return {compatibility_identity(artifact): artifact for artifact in previous.packages}
    if history.schema_version not in (2, 3):
        raise RuntimeManifestTransitionError("history manifest must use schema_version 2 or 3")
    _validate_manifest_uniqueness(history, label="history")
    recorded = {compatibility_identity(artifact): artifact for artifact in history.packages}
    previous_ids = {artifact.artifact_id for artifact in history.packages}
    previous_urls = {artifact.url for artifact in history.packages}
    for artifact in previous.packages:
        key = compatibility_identity(artifact)
        old = recorded.get(key)
        if old is not None and previous.schema_version == 1:
            if not _same_artifact(old, artifact):
                raise RuntimeManifestTransitionError(
                    "legacy manifest differs from recorded history; restore versioned data"
                )
            continue
        if old is not None:
            _validate_stream_transition(old, artifact, previous_schema=2)
        if old is None or artifact.sha256 != old.sha256:
            _reject_reused_previous_identity(artifact, previous_ids=previous_ids, previous_urls=previous_urls)
        recorded[key] = artifact
    return recorded


def supported_release_manifest(
    previous: RuntimeManifest,
    selected: tuple[RemoteArtifact, ...],
    *,
    previous_release: str | None,
    release: str,
    history: RuntimeManifest | None = None,
) -> RuntimeManifest:
    """Select both platforms; retire 0.x only at an authorized release boundary."""
    preserve_stable = _preserve_stable_streams(previous, previous_release=previous_release, release=release)
    if len(selected) != 2 or {(p.platform, p.arch) for p in selected} != {
        ("macos", "arm64"),
        ("windows", "x64"),
    }:
        raise RuntimeManifestTransitionError("release requires one macOS arm64 and one Windows x64 package")
    selected_keys = {runtime_requirement(p) for p in selected}
    # A package built during 0.x may still serve 1.x. Its build version is not a retirement signal.
    retained = (
        tuple(p for p in previous.packages if runtime_requirement(p) not in selected_keys) if preserve_stable else ()
    )
    candidate = RuntimeManifest(schema_version=3, packages=retained + selected)
    retired = frozenset(compatibility_identity(p) for p in previous.packages) - frozenset(
        compatibility_identity(p) for p in candidate.packages
    )
    validate_manifest_transition(previous, candidate, retired_streams=retired, history=history)
    return candidate


def _preserve_stable_streams(previous: RuntimeManifest, *, previous_release: str | None, release: str) -> bool:
    version = _release_number(release)
    prior = _release_number(previous_release) if previous_release is not None else None
    if version[0] not in (0, 1) or (prior is not None and version < prior):
        raise RuntimeManifestTransitionError("unsupported major version or release downgrade")
    preserve_stable = prior is not None and prior[0] == 1
    if not preserve_stable and any(_release_number(p.nexus_web_ui_version)[0] != 0 for p in previous.packages):
        raise RuntimeManifestTransitionError("existing stable packages require a previous release record")
    return preserve_stable


def _release_number(value: str) -> tuple[int, int, int]:
    if re.fullmatch(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)", value) is None:
        raise RuntimeManifestTransitionError("release must be a three-part version")
    major, minor, patch = value.split(".")
    return int(major), int(minor), int(patch)


def _validate_candidate(manifest: RuntimeManifest) -> None:
    if manifest.schema_version not in (2, 3):
        raise RuntimeManifestTransitionError("candidate manifest must use schema_version 2 or 3")
    _validate_manifest_uniqueness(manifest, label="candidate")
    if len({runtime_requirement(item) for item in manifest.packages}) != len(manifest.packages):
        raise RuntimeManifestTransitionError("candidate manifest offers multiple artifacts for the same host interface")
    releases = [
        (item.platform, item.arch, item.runtime_release_version)
        for item in manifest.packages
        if item.runtime_release_version is not None
    ]
    if len(releases) != len(set(releases)):
        raise RuntimeManifestTransitionError("different packages share the same platform runtime_release_version")


def _validate_manifest_uniqueness(manifest: RuntimeManifest, *, label: str) -> None:
    artifact_ids: set[str] = set()
    artifact_urls: set[str] = set()
    artifact_hashes: set[str] = set()
    compatibility_keys: set[RuntimeCompatibilityIdentity] = set()
    for artifact in manifest.packages:
        compatibility_key = compatibility_identity(artifact)
        if (
            artifact.artifact_id in artifact_ids
            or artifact.url in artifact_urls
            or artifact.sha256 in artifact_hashes
            or compatibility_key in compatibility_keys
        ):
            raise RuntimeManifestTransitionError(f"{label} manifest carries duplicate artifact identities")
        artifact_ids.add(artifact.artifact_id)
        artifact_urls.add(artifact.url)
        artifact_hashes.add(artifact.sha256)
        compatibility_keys.add(compatibility_key)


def _reject_reused_previous_identity(
    artifact: RemoteArtifact,
    *,
    previous_ids: set[str],
    previous_urls: set[str],
) -> None:
    if artifact.artifact_id in previous_ids or artifact.url in previous_urls:
        raise RuntimeManifestTransitionError("new or changed artifact reused an identity from another release stream")


def _validate_stream_transition(
    previous: RemoteArtifact,
    candidate: RemoteArtifact,
    *,
    previous_schema: int,
) -> None:
    key = compatibility_identity(candidate)
    if previous_schema == 1:
        if candidate.runtime_revision != 1:
            raise RuntimeManifestTransitionError(
                f"legacy compatibility stream must bootstrap at runtime_revision 1: {key!r}"
            )
        if previous.sha256 == candidate.sha256:
            if not _same_artifact(previous, candidate):
                raise RuntimeManifestTransitionError(
                    f"legacy bootstrap changed immutable artifact metadata without changing SHA-256: {key!r}"
                )
        elif candidate.artifact_id == previous.artifact_id or candidate.url == previous.url:
            raise RuntimeManifestTransitionError(f"changed legacy artifact must use a new artifact_id and URL: {key!r}")
        return
    if previous.sha256 == candidate.sha256:
        if previous != candidate:
            raise RuntimeManifestTransitionError(
                f"unchanged artifact must keep its revision and immutable metadata: {key!r}"
            )
        return
    if previous.runtime_release_version is not None and (
        candidate.runtime_release_version is None
        or release_version_key(candidate.runtime_release_version)
        <= release_version_key(previous.runtime_release_version)
    ):
        raise RuntimeManifestTransitionError("changed artifact must increase runtime_release_version")
    if candidate.runtime_revision <= previous.runtime_revision:
        raise RuntimeManifestTransitionError(f"changed artifact must increase runtime_revision: {key!r}")
    if candidate.artifact_id == previous.artifact_id or candidate.url == previous.url:
        raise RuntimeManifestTransitionError(f"changed artifact must use a new artifact_id and URL: {key!r}")


def _same_artifact(previous: RemoteArtifact, candidate: RemoteArtifact) -> bool:
    return (
        previous.artifact_id,
        previous.nexus_web_ui_version,
        previous.url,
        previous.size_bytes,
        previous.unpacked_size_bytes,
        previous.sha256,
    ) == (
        candidate.artifact_id,
        candidate.nexus_web_ui_version,
        candidate.url,
        candidate.size_bytes,
        candidate.unpacked_size_bytes,
        candidate.sha256,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument(
        "--allow-removed-streams",
        action="store_true",
        help="Allow an explicitly managed test source to retire compatibility streams.",
    )
    args = parser.parse_args(argv)
    previous = parse_manifest_text(args.previous.read_text(encoding="utf-8"))
    candidate = parse_manifest_text(args.candidate.read_text(encoding="utf-8"))
    validate_manifest_transition(
        previous,
        candidate,
        allow_removed_streams=args.allow_removed_streams,
    )
    sys.stdout.write("Runtime manifest transition is valid.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["RuntimeManifestTransitionError", "main", "supported_release_manifest", "validate_manifest_transition"]
