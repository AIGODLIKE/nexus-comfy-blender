"""Recoverable maintainer delivery of one complete, prevalidated framework change."""

from __future__ import annotations

import json
import shutil
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import cast

from nexus_web.build_scripts._shared.runtime_inputs import repository_paths
from nexus_web.build_scripts.generators.provider_build import check_build
from nexus_web.build_scripts.generators.release_version import assert_release_version_current
from nexus_web.contracts.json import JSONValue, is_object_mapping
from nexus_web.identity.build_validation import BUILD_RECORD, BuildIdentity, check_delivery, framework_paths
from nexus_web.runtime.availability.package.file_lock import SystemFileLock
from nexus_web.runtime.availability.package.file_operations import fsync_directory, fsync_tree, sha256_file
from nexus_web.runtime.availability.package.public_runtime import atomic_write_json
from nexus_web.runtime.helper.frame_broker_service import _replace_service_file

_STATE = ".cache/framework-update"
Checkpoint = Callable[[str], None]


def _inventory(root: Path, extra: tuple[str, ...]) -> dict[str, str]:
    return {
        name: sha256_file(root / name)
        for name in sorted({*repository_paths(root), *extra})
        if (root / name).is_file() and not name.startswith(_STATE + "/") and name != _STATE + ".lock"
    }


def _target(root: Path, name: str) -> Path:
    path = root / name
    if Path(name).is_absolute() or ".." in Path(name).parts or path.resolve() != root.resolve() / name:
        raise ValueError("Framework recovery path is not a regular repository path.")
    if path.exists() and not path.is_file():
        raise ValueError("Framework recovery target is not a file.")
    return path


def _read(root: Path) -> dict[str, JSONValue]:
    raw: object = json.loads((root / _STATE / "state.json").read_text(encoding="utf-8"))
    if not is_object_mapping(raw) or raw.get("schema_version") != 1:
        raise ValueError("Invalid framework recovery record; manual recovery is required.")
    return cast(dict[str, JSONValue], raw)


def _files(state: dict[str, JSONValue]) -> dict[str, dict[str, JSONValue]]:
    files = state.get("files")
    if not is_object_mapping(files) or not files or not all(is_object_mapping(value) for value in files.values()):
        raise ValueError("Framework recovery file list is invalid.")
    return cast(dict[str, dict[str, JSONValue]], files)


def _check_registered_state(root: Path, state: dict[str, JSONValue]) -> None:
    files = _files(state)
    baseline = state.get("unchanged")
    if not is_object_mapping(baseline):
        raise ValueError("Framework recovery baseline is invalid.")
    inventory = _inventory(root, tuple(files))
    if {name: digest for name, digest in inventory.items() if name not in files} != baseline:
        raise ValueError("Unregistered framework files changed during maintenance; refusing to overwrite them.")
    for name, entry in files.items():
        path = _target(root, name)
        actual = sha256_file(path) if path.exists() else None
        if actual not in (entry.get("old"), entry.get("new")):
            raise ValueError("A registered framework file was independently modified: " + name)


def _require_version_files(root: Path, state: dict[str, JSONValue], version: str) -> None:
    for name, entry in _files(state).items():
        path = _target(root, name)
        if (sha256_file(path) if path.exists() else None) != entry[version]:
            raise ValueError("Framework files no longer match the recorded version.")


def _content_identity(root: Path) -> BuildIdentity:
    # An accepted rollback can predate a Git pull. Its exact bytes and recorded
    # identity remain mandatory; new candidates still pass check_build/history.
    assert_release_version_current(repo_root=root)
    paths = framework_paths(tomllib.loads((root / "blender_manifest.toml").read_text(encoding="utf-8")))
    return check_delivery(root / "nexus_web", paths)


def _check_restored_identity(root: Path, state: dict[str, JSONValue]) -> None:
    if _content_identity(root).fingerprint != state["old_identity"]:
        raise ValueError("Restored framework identity differs from the accepted recovery record.")


def _cleanup(root: Path) -> None:
    snapshot = root / _STATE
    # Keep the phase marker until all rollback data is gone. A cleanup failure
    # can therefore resume without rolling back an already confirmed version.
    for name in ("old", "new"):
        if (snapshot / name).exists():
            shutil.rmtree(snapshot / name)
    (snapshot / "state.json").unlink()
    fsync_directory(snapshot)
    snapshot.rmdir()
    fsync_directory(snapshot.parent)


def _recover_locked(root: Path) -> None:
    snapshot = root / _STATE
    if not (snapshot / "state.json").exists():
        if snapshot.exists():
            shutil.rmtree(snapshot)  # No state means preparation never reached its first mutation.
        return
    state = _read(root)
    _check_registered_state(root, state)
    if state["phase"] in {"confirmed", "rolled_back"}:
        _require_version_files(root, state, "new" if state["phase"] == "confirmed" else "old")
        if state["phase"] == "confirmed":
            check_build(root)
        else:
            _check_restored_identity(root, state)
        _cleanup(root)
        return
    if state["phase"] not in {"prepared", "applying", "verifying"}:
        raise ValueError("Unknown framework recovery phase.")
    for name, entry in _files(state).items():
        if entry["old"] is not None and sha256_file(snapshot / "old" / name) != entry["old"]:
            raise ValueError("Framework rollback content is damaged; stop using this checkout.")
    for name, entry in sorted(
        _files(state).items(), key=lambda item: item[0] == "nexus_web/identity/provider_build.py"
    ):
        target = _target(root, name)
        if entry["old"] is None:
            target.unlink(missing_ok=True)
            if target.parent.exists():
                fsync_directory(target.parent)
        else:
            _replace_service_file(snapshot / "old" / name, target)
    _check_restored_identity(root, state)
    state["phase"] = "rolled_back"
    atomic_write_json(snapshot / "state.json", state)
    _cleanup(root)


def recover_framework_update(root: Path, *, assert_idle: Callable[[], None]) -> None:
    root = root.resolve()
    with SystemFileLock(root / ".cache/framework-update.lock"):
        assert_idle()
        _recover_locked(root)


def _prepare_candidate(source: Path, target: Path, paths: tuple[str, ...]) -> tuple[dict[str, JSONValue], list[str]]:
    old = _content_identity(target)
    new, _ = check_build(source)
    before = _inventory(target, paths)
    after = _inventory(source, paths)
    changed = {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)}
    if changed != set(paths):
        raise ValueError("Candidate differences do not match the registered framework change list.")
    snapshot = target / _STATE
    files: dict[str, JSONValue] = {}
    # Install the lightweight loading guard first and the complete identity last.
    guard, identity = "nexus_web/identity/provider_build.py", "nexus_web/" + BUILD_RECORD
    ordered = sorted(paths, key=lambda name: (name == identity, name != guard, name))
    for name in ordered:
        for label, root in (("old", target), ("new", source)):
            path = _target(root, name)
            if path.is_file():
                saved = snapshot / label / name
                _replace_service_file(path, saved)
                expected = before.get(name) if label == "old" else after.get(name)
                if sha256_file(saved) != expected:
                    raise ValueError("Framework snapshot differs from its frozen content.")
        files[name] = {"old": before.get(name), "new": after.get(name)}
    state: dict[str, JSONValue] = {
        "schema_version": 1,
        "phase": "prepared",
        "old_identity": old.fingerprint,
        "new_identity": new.fingerprint,
        "files": files,
        "unchanged": {name: digest for name, digest in before.items() if name not in files},
    }
    fsync_tree(snapshot)
    atomic_write_json(snapshot / "state.json", state)
    fsync_directory(snapshot.parent)
    fsync_directory(target)
    return state, ordered


def _apply_candidate_files(
    target: Path,
    state: dict[str, JSONValue],
    ordered: list[str],
    assert_idle: Callable[[], None],
    checkpoint: Checkpoint,
) -> None:
    snapshot = target / _STATE
    for name in ordered:
        _check_registered_state(target, state)
        assert_idle()
        entry = _files(state)[name]
        path = _target(target, name)
        if entry["new"] is None:
            path.unlink()
            fsync_directory(path.parent)
        else:
            candidate = snapshot / "new" / name
            if sha256_file(candidate) != entry["new"]:
                raise ValueError("Prepared framework candidate changed.")
            _replace_service_file(candidate, path)
        checkpoint("replaced:" + name)
    # New source directories must be durable before recording confirmation.
    directories = {parent for name in ordered for parent in (target / name).parents if parent.is_relative_to(target)}
    for directory in sorted(directories, key=lambda path: len(path.parts), reverse=True):
        if directory.is_dir():
            fsync_directory(directory)


def publish_framework_update(
    *,
    source: Path,
    target: Path,
    paths: tuple[str, ...],
    assert_idle: Callable[[], None],
    confirm: Callable[[], None],
    checkpoint: Checkpoint = lambda _phase: None,
) -> None:
    """Use the existing maintenance snapshot/confirmation model without changing runtime selection."""
    source, target = source.resolve(), target.resolve()
    if source == target or not paths or len(paths) != len(set(paths)):
        raise ValueError("A distinct candidate and an exact, unique change list are required.")
    with SystemFileLock(target / ".cache/framework-update.lock"):
        assert_idle()
        _recover_locked(target)
        state, ordered = _prepare_candidate(source, target, paths)
        snapshot = target / _STATE
        checkpoint("prepared")
        try:
            state["phase"] = "applying"
            atomic_write_json(snapshot / "state.json", state)
            _apply_candidate_files(target, state, ordered, assert_idle, checkpoint)
            _require_version_files(target, state, "new")
            check_build(target)
            state["phase"] = "verifying"
            atomic_write_json(snapshot / "state.json", state)
            checkpoint("verifying")
            confirm()
            _check_registered_state(target, state)
            _require_version_files(target, state, "new")
            check_build(target)
            state["phase"] = "confirmed"
            atomic_write_json(snapshot / "state.json", state)
            checkpoint("confirmed")
        except (OSError, ValueError, RuntimeError):
            assert_idle()
            _recover_locked(target)
            raise
        _cleanup(target)
        checkpoint("cleanup_complete")


def deliver_macos_framework(source: Path, target: Path, paths: tuple[str, ...], *, recover: bool = False) -> None:
    """Deliver a prepared bridge/source update while preserving the selected runtime byte for byte."""
    import os

    from nexus_web.build_scripts.macos.bridge_delivery import validate_bridge_delivery
    from nexus_web.build_scripts.macos.build_proof import validate_macos_proof_source
    from nexus_web.build_scripts.macos.runtime_confirmation import confirm_macos_runtime
    from nexus_web.build_scripts.macos.runtime_transaction import (
        ConfigName,
        _activate_published_identity,
        assert_macos_runtime_idle,
    )
    from nexus_web.native.abi import expected_bridge_filename
    from nexus_web.runtime.availability.package.install import public_runtime_layout
    from nexus_web.runtime.availability.package.install_model import PublicRuntimeInstallError
    from nexus_web.runtime.availability.package.macos_build_proof import (
        load_native_build_proof,
        proof_path,
        verify_macos_build_signature,
    )
    from nexus_web.runtime.availability.package.ownership import own_runtime_transaction
    from nexus_web.runtime.availability.package.public_runtime import read_current_pointer
    from nexus_web.runtime_downloader.compatible_update import read_compatible_update_marker

    layout = public_runtime_layout("macos", "arm64")

    def idle() -> None:
        # The unchanged broker does not load the framework or its bridge library.
        assert_macos_runtime_idle(layout, check_broker=False)

    with own_runtime_transaction(layout):
        if read_compatible_update_marker(layout) is not None:
            raise PublicRuntimeInstallError("Complete the pending runtime update before framework maintenance.")
        if recover:
            recover_framework_update(target, assert_idle=idle)
            return
        bridge = source / "nexus_web/bundles/macos/arm64" / expected_bridge_filename("macos", "arm64")
        validate_bridge_delivery(bridge, repo_root=source)
        app = layout.package_root(read_current_pointer(layout).package_id)
        validate_macos_proof_source(app, repo_root=source)
        verify_macos_build_signature(app)
        pointer = layout.current_pointer_path.read_bytes()
        identity, _ = check_build(source)

        def confirm() -> None:
            previous = os.environ.get("NEXUS_WEB_MAINTENANCE_CONFIRM")
            os.environ["NEXUS_WEB_MAINTENANCE_CONFIRM"] = identity.fingerprint
            try:
                config = cast(ConfigName, load_native_build_proof(proof_path(app)).config)
                _activate_published_identity(app, config)
                confirm_macos_runtime(app, repo_root=target)
            finally:
                if previous is None:
                    os.environ.pop("NEXUS_WEB_MAINTENANCE_CONFIRM", None)
                else:
                    os.environ["NEXUS_WEB_MAINTENANCE_CONFIRM"] = previous
            if layout.current_pointer_path.read_bytes() != pointer:
                raise ValueError("Runtime selection changed during a framework-only delivery.")
            verify_macos_build_signature(app)
            validate_macos_proof_source(app, repo_root=target)

        publish_framework_update(source=source, target=target, paths=paths, assert_idle=idle, confirm=confirm)
