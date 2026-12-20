"""Pure in-memory election and content-identity checks for the existing registry."""

from __future__ import annotations

from typing import cast

from ..contracts.provider import (
    PROVIDER_CAPABILITY_ABI,
    WINDOW_FILL_AREA_CAPABILITY,
    WINDOW_LAYOUT_UPDATE_CAPABILITY,
    WINDOW_SIDE_PANELS_CAPABILITY,
)
from ..identity.build_validation import (
    LEGACY_GENERATION,
    LEGACY_RELEASE,
    BuildIdentity,
    BuildIdentityError,
    validate_identity,
    version_parts,
)
from .hooks import candidate_metadata, coerce_provider_endpoint

_WEB_API_VERSION = "web-api/v1"
_WEB_PROTOCOL_VERSION = 1
_CAPABILITY_ABI = PROVIDER_CAPABILITY_ABI
_BASE_CAPABILITIES = (
    "availability",
    "browser_control",
    "client_dispose",
    "helper_control",
    "host_activation",
    "native_responsibility",
    "owner_maintenance",
    "runtime_diagnostics",
    "window_host",
    "window_source",
    "webui_bridge",
)
_REQUIRED_CAPABILITIES = frozenset(_BASE_CAPABILITIES)
_CAPABILITY_SET = (
    *_BASE_CAPABILITIES,
    WINDOW_SIDE_PANELS_CAPABILITY,
    WINDOW_FILL_AREA_CAPABILITY,
    WINDOW_LAYOUT_UPDATE_CAPABILITY,
)


def _is_compatible_candidate(candidate: dict[str, object]) -> bool:
    capabilities = candidate.get("capability_set")
    capability_items = cast(tuple[object, ...], capabilities) if isinstance(capabilities, tuple) else ()
    return (
        candidate.get("web_api_version") == _WEB_API_VERSION
        and candidate.get("web_protocol_version") == _WEB_PROTOCOL_VERSION
        and candidate.get("capability_abi") == _CAPABILITY_ABI
        and isinstance(capabilities, tuple)
        and all(isinstance(item, str) for item in capability_items)
        and _REQUIRED_CAPABILITIES.issubset(cast(tuple[str, ...], capabilities))
        and coerce_provider_endpoint(candidate.get("endpoint")) is not None
    )


def _select_active_candidate(candidates: tuple[object, ...]) -> dict[str, object] | None:
    compatible = tuple(
        candidate
        for candidate in (candidate_metadata(value) for value in candidates)
        if candidate is not None and _is_compatible_candidate(candidate)
    )
    if not compatible:
        return None
    target = max(compatible, key=_candidate_sort_key)
    group = tuple(
        candidate
        for candidate in (candidate_metadata(value) for value in candidates)
        if candidate is not None
        and candidate["release_version"] == target["release_version"]
        and candidate["priority"] == target["priority"]
    )
    _validate_group(group)
    return target


def _candidate_sort_key(candidate: dict[str, object]) -> tuple[tuple[int, ...], str, int, str, str]:
    return (
        *_candidate_version_key(candidate),
        cast(str, candidate["publisher_id"]),
        cast(str, candidate["owner_id"]),
    )


def _candidate_version_key(candidate: dict[str, object]) -> tuple[tuple[int, ...], str, int]:
    release = cast(str, candidate["release_version"])
    return _web_version_sort_key(release), release, cast(int, candidate["priority"])


def binding_requires_restart(candidate: dict[str, object], active: dict[str, object]) -> bool:
    """Compare framework requirements, never the name-based election tie-break."""
    candidate_build_identity(candidate)
    required = _candidate_version_key(candidate)
    available = _candidate_version_key(active)
    if required == available:
        _validate_group((candidate, active))
    return required > available


def _web_version_sort_key(label: str) -> tuple[int, ...]:
    parts: list[int] = []
    for raw_part in label.split("."):
        if not raw_part.isdecimal():
            return ()
        try:
            parts.append(int(raw_part))
        except ValueError as exc:
            raise BuildIdentityError("Framework release contains an invalid numeric component.") from exc
    return tuple(parts)


def candidate_build_identity(candidate: dict[str, object]) -> BuildIdentity | None:
    release = version_parts(candidate.get("release_version"))
    generation = candidate.get("priority")
    has_identity = "build_format" in candidate or "content_sha256" in candidate
    if (
        not has_identity
        and release <= LEGACY_RELEASE
        and type(generation) is int
        and 0 <= generation <= LEGACY_GENERATION
    ):
        return None
    return validate_identity(
        candidate.get("build_format"), candidate.get("release_version"), generation, candidate.get("content_sha256")
    )


def _validate_group(group: tuple[dict[str, object], ...]) -> None:
    try:
        identities = tuple(candidate_build_identity(candidate) for candidate in group)
        if all(identity is None for identity in identities):
            return
        if len(set(identities)) != 1:
            raise BuildIdentityError("Same generation has different framework content.")
        if any(coerce_provider_endpoint(candidate.get("endpoint")) is None for candidate in group):
            raise BuildIdentityError("Same framework identity has an invalid or incompatible endpoint.")
        declarations = {
            (
                candidate["web_api_version"],
                candidate["web_protocol_version"],
                candidate["capability_abi"],
                frozenset(cast(tuple[str, ...], candidate["capability_set"])),
            )
            for candidate in group
        }
        if len(declarations) != 1:
            raise BuildIdentityError("Same framework identity has inconsistent protocol, ABI or capabilities.")
    except BuildIdentityError as exc:
        sources = "; ".join(_describe(candidate) for candidate in group)
        raise BuildIdentityError(
            f"Nexus Web provider identity conflict: {exc} [{sources}]. "
            "Resolve conflicting copies, then fully quit and restart Blender; restarting alone does not repair them."
        ) from exc


def _describe(candidate: dict[str, object]) -> str:
    fingerprint = candidate.get("content_sha256")
    proof = fingerprint[:12] if isinstance(fingerprint, str) else "unproven legacy content"
    return f"{candidate['owner_id']} source={candidate['runtime_root']} release={candidate['release_version']} generation={candidate['priority']} sha256={proof}"


def election_diagnostics(candidates: tuple[object, ...], active_owner: object) -> str:
    members = tuple(candidate_metadata(value) for value in candidates)
    active = next(
        (candidate for candidate in members if candidate is not None and candidate["owner_id"] == active_owner), None
    )
    current = "none" if active is None else _describe(active)
    try:
        target = _select_active_candidate(candidates)
        return f"current=[{current}] highest=[{'none' if target is None else _describe(target)}]"
    except BuildIdentityError as exc:
        return f"current=[{current}] conflict=[{exc}]"
