"""Shared install-transaction model: errors, results, and the recovery marker."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, cast

from ....contracts.json import expect_int, expect_optional_str, expect_str, is_object_mapping
from ....identity.runtime import WINDOWS_RUNTIME_EXE_NAME
from .file_operations import filesystem_path, fsync_directory
from .public_runtime import (
    PublicRuntimePackageLayout,
    atomic_write_json,
    parse_runtime_pointer_bytes,
    read_runtime_pointer_file,
    validate_runtime_install_id,
    validate_runtime_package_id,
)

INSTALL_PENDING_SCHEMA_VERSION: Final = 1
UPDATE_PENDING_FILENAME: Final = "update_pending.json"
_INSTALL_PENDING_KEYS: Final = frozenset(
    {"schema_version", "transaction_id", "previous_package_id", "new_package_id", "phase"}
)

InstallPendingPhase = Literal["publishing", "cleanup"]


class PublicRuntimeInstallError(RuntimeError):
    """Raised when a public runtime package install cannot finish safely."""

    def __init__(
        self, message: str, *, reason: str | None = None, path: Path | None = None, remaining: int | None = None
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.path = path
        self.remaining = remaining


@dataclass(frozen=True, slots=True)
class PublicRuntimeInstallResult:
    """Result of installing one runtime package into the public store."""

    package_id: str
    install_id: str
    package_bytes: int
    required_free_bytes: int
    staging_path: Path
    version_dir: Path
    package_root: Path
    ready_path: Path
    current_pointer_path: Path


@dataclass(frozen=True, slots=True)
class InstallPendingMarker:
    """Durable recovery pointer for one interrupted public install transaction."""

    transaction_id: str
    previous_package_id: str | None
    new_package_id: str
    phase: InstallPendingPhase


@dataclass(frozen=True, slots=True)
class RepairPointerSnapshot:
    """The exact file, or recorded absence, from before a Mac repair."""

    saved_file: Path | None

    def matches(self, current: Path) -> bool:
        if self.saved_file is None:
            return not current.exists()
        return current.is_file() and current.read_bytes() == self.saved_file.read_bytes()


_MAX_POINTER_BYTES: Final = 64 * 1024


@dataclass(frozen=True, slots=True)
class WindowsRepairPointer:
    """A repair can start with an unreadable or absent current.json."""

    data: bytes | None

    @classmethod
    def capture(cls, path: Path) -> WindowsRepairPointer:
        try:
            with path.open("rb") as stream:
                data = stream.read(_MAX_POINTER_BYTES + 1)
        except FileNotFoundError:
            return cls(None)
        if len(data) > _MAX_POINTER_BYTES:
            raise PublicRuntimeInstallError("Original runtime pointer is too large to journal safely", path=path)
        return cls(data)

    @classmethod
    def decode(cls, value: object, old_id: str | None) -> WindowsRepairPointer:
        if value is None and old_id is None:
            return cls(None)
        if not isinstance(value, str) or len(value) > 2 * _MAX_POINTER_BYTES:
            raise ValueError("invalid saved repair pointer")
        data = bytes.fromhex(value)
        if data.hex() != value:
            raise ValueError("invalid saved repair pointer encoding")
        if old_id is not None and parse_runtime_pointer_bytes(data).package_id != old_id:
            raise ValueError("saved repair pointer selects a different package")
        return cls(data)

    def matches(self, current: Path) -> bool:
        return self == self.capture(current)


_MARKER_KEYS: Final = frozenset({"schema_version", "transaction_id", "old_package_id", "new_package_id", "phase"})
_PHASES: Final = frozenset({"prepared", "old_stashed", "switched", "confirmed", "rolling_back", "rolled_back"})


@dataclass(frozen=True, slots=True)
class CompatibleUpdateMarker:
    """Minimum durable facts needed to restore either side of a switch."""

    transaction_id: str
    old_package_id: str | None
    new_package_id: str
    phase: str
    windows_pointer: WindowsRepairPointer | None = None

    @classmethod
    def from_payload(cls, payload: Mapping[str, object], platform: str) -> CompatibleUpdateMarker:
        schema = payload.get("schema_version")
        has_pointer = platform == "windows" and "windows_repair_pointer" in payload
        expected_keys = _MARKER_KEYS | {"windows_repair_pointer"} if has_pointer else _MARKER_KEYS
        if frozenset(payload) != expected_keys or type(schema) is not int or schema != 1:
            raise PublicRuntimeInstallError("compatible update marker fields are invalid")
        transaction_id = payload.get("transaction_id")
        old_package_id = payload.get("old_package_id")
        new_package_id = payload.get("new_package_id")
        phase = payload.get("phase")
        _validate_marker_identities(transaction_id, old_package_id, new_package_id, platform == "macos" or has_pointer)
        try:
            pointer = (
                WindowsRepairPointer.decode(payload["windows_repair_pointer"], cast(str | None, old_package_id))
                if has_pointer
                else None
            )
        except (ValueError, RecursionError) as exc:
            raise PublicRuntimeInstallError(f"Invalid Windows repair pointer: {exc}") from exc
        if not isinstance(phase, str) or phase not in _PHASES:
            raise PublicRuntimeInstallError("compatible update marker phase is invalid")
        return cls(
            transaction_id=validate_runtime_package_id(cast(str, transaction_id)),
            old_package_id=None if old_package_id is None else validate_runtime_package_id(cast(str, old_package_id)),
            new_package_id=validate_runtime_package_id(cast(str, new_package_id)),
            phase=phase,
            windows_pointer=pointer,
        )


def _validate_marker_identities(
    transaction_id: object, old_package_id: object, new_package_id: object, allow_missing: bool
) -> None:
    if not all(isinstance(value, str) and value for value in (transaction_id, new_package_id)):
        raise PublicRuntimeInstallError("compatible update marker identities are invalid")
    if old_package_id is None:
        if not allow_missing:
            raise PublicRuntimeInstallError("compatible update marker identities are invalid")
    elif not isinstance(old_package_id, str) or old_package_id == new_package_id:
        raise PublicRuntimeInstallError("compatible update marker identities are invalid")


def read_repair_pointer_snapshot(
    root: Path, *, platform_name: str, old_package_id: str | None
) -> RepairPointerSnapshot | None:
    """Read pre-switch repair evidence while accepting ordinary updates without a snapshot."""
    try:
        snapshot = _load_repair_pointer_snapshot(root)
        if snapshot is None:
            # Mac repairs save the service before writing the pointer snapshot and switch marker.
            if (
                old_package_id is None
                or (root / "frame_broker_state.json").exists()
                or (root / "bridge-files.json").exists()
            ):
                raise ValueError("missing pre-repair pointer evidence")
            return None
        if platform_name != "macos":
            raise ValueError("unexpected Mac repair snapshot")
        if old_package_id is not None:
            saved = snapshot.saved_file
            if saved is None or read_runtime_pointer_file(saved).package_id != old_package_id:
                raise ValueError("saved pointer does not select the recorded original package")
        return snapshot
    except (OSError, ValueError, RecursionError, PublicRuntimeInstallError) as exc:
        raise PublicRuntimeInstallError(f"Mac repair pointer snapshot is invalid: {exc}", path=root) from exc


def _load_repair_pointer_snapshot(root: Path) -> RepairPointerSnapshot | None:
    state = root / "pointer-state.json"
    saved = root / "current-pointer.json"
    if state.is_symlink() or saved.is_symlink():
        raise ValueError("snapshot path is a link")
    if not state.exists() and not saved.exists():
        return None
    if not state.is_file():
        raise ValueError("missing snapshot state")
    value: object = json.loads(state.read_text(encoding="utf-8"), object_pairs_hook=_install_pending_pairs)
    if not is_object_mapping(value) or set(value) != {"existed"} or type(value["existed"]) is not bool:
        raise ValueError("invalid existence flag")
    if value["existed"] and saved.is_file():
        return RepairPointerSnapshot(saved)
    if not value["existed"] and not saved.exists():
        return RepairPointerSnapshot(None)
    raise ValueError("saved file disagrees with the existence flag")


def validate_runtime_install_location(layout: PublicRuntimePackageLayout, package_id: str) -> None:
    """Reject destinations the Windows CEF loader cannot launch before switching.

    Package data can use extended-length paths, but the current CEF loader and
    Win32 process working directory still require a short executable location.
    Count UTF-16 code units with the namespace prefix; leave room for the NUL.
    """
    if os.name != "nt" or layout.platform_name != "windows":
        return
    executable = filesystem_path(layout.package_root(package_id) / WINDOWS_RUNTIME_EXE_NAME)
    if len(str(executable).encode("utf-16-le")) // 2 >= 260:
        raise PublicRuntimeInstallError(
            "运行组件安装位置过长，Windows 无法从该位置启动组件。安装未继续切换或清理组件，请使用较短的组件目录后重试。"
        )


def _read_install_pending_payload(path: Path) -> Mapping[str, object] | None:
    try:
        if not path.is_file():
            path.lstat()
            raise PublicRuntimeInstallError("Public runtime install recovery marker is not a regular file.")
        raw: object = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_install_pending_pairs)
    except FileNotFoundError:
        return None
    except PublicRuntimeInstallError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise PublicRuntimeInstallError(f"Public runtime install recovery marker cannot be read: {exc}") from exc
    if not is_object_mapping(raw):
        raise PublicRuntimeInstallError("Public runtime install recovery marker must be an object.")
    return cast(Mapping[str, object], raw)


def read_install_pending_marker(layout: PublicRuntimePackageLayout) -> InstallPendingMarker | None:
    """Read the recovery marker, rejecting any unreadable or unknown payload."""

    payload = _read_install_pending_payload(layout.install_pending_path)
    if payload is None:
        return None
    unknown_keys = tuple(key for key in payload if key not in _INSTALL_PENDING_KEYS)
    if unknown_keys:
        raise PublicRuntimeInstallError(f"Install recovery marker carries unknown fields: {unknown_keys!r}")

    def _field_error(field: str) -> PublicRuntimeInstallError:
        return PublicRuntimeInstallError(f"Install recovery marker field is invalid: {field}")

    schema_version = expect_int(payload, "schema_version", error=_field_error)
    if schema_version != INSTALL_PENDING_SCHEMA_VERSION:
        raise PublicRuntimeInstallError("Install recovery marker schema_version is not supported.")
    transaction_id = expect_str(payload, "transaction_id", error=_field_error)
    previous_package_id = expect_optional_str(payload, "previous_package_id", error=_field_error)
    new_package_id = expect_str(payload, "new_package_id", error=_field_error)
    for label, candidate in (
        ("transaction_id", transaction_id),
        ("previous_package_id", previous_package_id),
        ("new_package_id", new_package_id),
    ):
        if candidate is None:
            continue
        try:
            if label == "transaction_id":
                validate_runtime_install_id(candidate)
            else:
                validate_runtime_package_id(candidate)
        except ValueError as exc:
            raise PublicRuntimeInstallError(f"Install recovery marker {label} is unsafe: {exc}") from exc
    phase = expect_str(payload, "phase", error=_field_error)
    if phase == "publishing":
        marker_phase: InstallPendingPhase = "publishing"
    elif phase == "cleanup":
        marker_phase = "cleanup"
    else:
        raise PublicRuntimeInstallError(f"Install recovery marker phase is unknown: {phase}")
    return InstallPendingMarker(
        transaction_id=transaction_id,
        previous_package_id=previous_package_id,
        new_package_id=new_package_id,
        phase=marker_phase,
    )


def write_install_pending_marker(layout: PublicRuntimePackageLayout, marker: InstallPendingMarker) -> None:
    """Atomically persist the install recovery marker."""

    if marker.phase not in ("publishing", "cleanup"):
        raise PublicRuntimeInstallError(f"Install recovery marker phase is unknown: {marker.phase}")
    previous_package_id = (
        validate_runtime_package_id(marker.previous_package_id) if marker.previous_package_id is not None else None
    )
    atomic_write_json(
        layout.install_pending_path,
        {
            "schema_version": INSTALL_PENDING_SCHEMA_VERSION,
            "transaction_id": validate_runtime_install_id(marker.transaction_id),
            "previous_package_id": previous_package_id,
            "new_package_id": validate_runtime_package_id(marker.new_package_id),
            "phase": marker.phase,
        },
    )


def remove_install_pending_marker(layout: PublicRuntimePackageLayout) -> None:
    """Remove the recovery marker once the transaction fully settled."""

    try:
        layout.install_pending_path.unlink()
    except FileNotFoundError:
        return
    fsync_directory(layout.root)


def _install_pending_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    payload: dict[str, object] = {}
    for key, value in pairs:
        if key in payload:
            raise PublicRuntimeInstallError(f"Install recovery marker carries a duplicate field: {key!r}")
        payload[key] = value
    return payload


__all__ = [
    "INSTALL_PENDING_SCHEMA_VERSION",
    "InstallPendingMarker",
    "InstallPendingPhase",
    "PublicRuntimeInstallError",
    "PublicRuntimeInstallResult",
    "read_install_pending_marker",
    "remove_install_pending_marker",
    "write_install_pending_marker",
]
