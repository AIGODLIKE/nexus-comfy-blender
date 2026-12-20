"""Freeze expected build and preload metadata; never replace live snapshots."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import cast

from ._release_version import WEB_VERSION_TEXT
from .build_validation import BUILD_RECORD, BuildIdentity, BuildIdentityError, parse_identity
from .preload import (
    MAX_PRELOAD_MANIFEST_BYTES,
    PRELOAD_MANIFEST_PATH,
    PreloadManifest,
    PreloadResourceError,
    parse_preload_manifest,
    read_bounded_file,
)

_FRAMEWORK_ROOT = Path(__file__).parent.parent
_BUILD_RECORD_BYTE_LIMIT = 4096


def _freeze() -> BuildIdentity | str:
    try:
        identity = parse_identity(read_bounded_file(_FRAMEWORK_ROOT / BUILD_RECORD, _BUILD_RECORD_BYTE_LIMIT))
        if identity.release_version != WEB_VERSION_TEXT:
            raise BuildIdentityError("Framework build identity differs from its own release projection.")
        return identity
    except (OSError, BuildIdentityError, PreloadResourceError) as exc:
        return str(exc)


_FROZEN_BUILD = _freeze()


def frozen_identity() -> BuildIdentity:
    if isinstance(_FROZEN_BUILD, str):
        raise BuildIdentityError(f"Invalid frozen framework identity: {_FROZEN_BUILD}")
    return _FROZEN_BUILD


def require_current_build_identity() -> BuildIdentity:
    """Reject a completed on-disk update at startup, without hashing framework code."""

    marker = _FRAMEWORK_ROOT.parent / ".cache/framework-update/state.json"
    if marker.exists():
        try:
            state: object = json.loads(read_bounded_file(marker, 1024 * 1024))
        except (OSError, ValueError, PreloadResourceError) as exc:
            raise PreloadResourceError("Framework maintenance recovery is required before loading.") from exc
        if (
            not isinstance(state, dict)
            or cast(dict[str, object], state).get("phase") != "verifying"
            or not cast(dict[str, object], state).get("new_identity")
            or os.environ.get("NEXUS_WEB_MAINTENANCE_CONFIRM") != state["new_identity"]
        ):
            raise PreloadResourceError("Framework update is unfinished. Complete maintenance recovery before loading.")
    expected = frozen_identity()
    try:
        current = parse_identity(read_bounded_file(_FRAMEWORK_ROOT / BUILD_RECORD, _BUILD_RECORD_BYTE_LIMIT))
    except (OSError, BuildIdentityError, PreloadResourceError) as exc:
        raise PreloadResourceError("Cannot verify the loaded framework identity. Restart Blender.") from exc
    if current != expected:
        raise PreloadResourceError("Framework files changed after import. Restart Blender before opening a page.")
    return expected


def _freeze_preload() -> PreloadManifest | str:
    try:
        manifest = parse_preload_manifest(
            read_bounded_file(_FRAMEWORK_ROOT / PRELOAD_MANIFEST_PATH, MAX_PRELOAD_MANIFEST_BYTES)
        )
        require_current_build_identity()
        return manifest
    except (OSError, BuildIdentityError, PreloadResourceError) as exc:
        return str(exc)


_FROZEN_PRELOAD = _freeze_preload()


def frozen_preload_manifest() -> PreloadManifest:
    if isinstance(_FROZEN_PRELOAD, str):
        raise PreloadResourceError(f"Invalid frozen preload metadata: {_FROZEN_PRELOAD}. Restart Blender.")
    return _FROZEN_PRELOAD
