"""Immutable preload bytes owned by the elected provider, not a helper or window."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

from ..identity.build_validation import BuildIdentity
from ..identity.preload import PreloadManifest, PreloadResourceEntry, PreloadResourceError, read_bounded_file
from ..identity.provider_build import frozen_preload_manifest, require_current_build_identity
from ..sharing import get_or_create_owned_state
from .local_page_mime import validate_local_page_mime

_FRAMEWORK_ROOT = Path(__file__).parent.parent


@dataclass(frozen=True, slots=True)
class PreparedPreloadResource:
    entry: PreloadResourceEntry
    content: bytes


@dataclass(frozen=True, slots=True)
class PreparedPreloadResources:
    identity: BuildIdentity
    manifest: PreloadManifest
    resources: tuple[PreparedPreloadResource, ...]


def _read_resource(root: Path, entry: PreloadResourceEntry) -> PreparedPreloadResource:
    try:
        source = (root / entry.path).resolve(strict=True)
        if not source.is_relative_to(root.resolve()) or not source.is_file():
            raise PreloadResourceError("Preload resource is not a contained file. Restart Blender.")
        content = read_bounded_file(source, entry.byte_length)
        text = content.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise PreloadResourceError(f"Cannot read preload resource {entry.path}. Restart Blender.") from exc
    if len(content) != entry.byte_length or hashlib.sha256(content).hexdigest() != entry.sha256:
        raise PreloadResourceError(
            f"Preload resource differs from the imported framework: {entry.path}. Restart Blender."
        )
    if "\x00" in text or "\r" in text or not text.endswith("\n") or text.endswith("\n\n"):
        raise PreloadResourceError(f"Invalid preload resource text: {entry.path}. Restart Blender.")
    if entry.format == "local-page-mime":
        validate_local_page_mime(content)
    return PreparedPreloadResource(entry, content)


def _prepare(identity: BuildIdentity, manifest: PreloadManifest) -> PreparedPreloadResources:
    resources = tuple(_read_resource(_FRAMEWORK_ROOT, entry) for entry in manifest.resources)
    require_current_build_identity()
    return PreparedPreloadResources(identity, manifest, resources)


def prepare_preload_resources() -> PreparedPreloadResources:
    """Prepare once per owner generation; call only at resource startup boundaries."""

    identity = require_current_build_identity()
    manifest = frozen_preload_manifest()
    prepared = get_or_create_owned_state(
        namespace="nexus_web.preload",
        name="resources",
        state_kind="framework_preload_resources",
        state_abi=1,
        factory=lambda: _prepare(identity, manifest),
    )
    if prepared.identity != identity or prepared.manifest != manifest:
        raise PreloadResourceError("Prepared preload resources belong to another framework. Restart Blender.")
    return prepared
