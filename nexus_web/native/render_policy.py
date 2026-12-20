"""Native render policy snapshot owned by Nexus UI Web."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Literal

from ..backend import current_blender_version, current_gpu_backend_type

RenderAlphaMode = Literal["premultiplied", "straight"]
SdfFragmentVariant = Literal["default", "mask_clip"]
BlendMode = Literal["ALPHA_PREMULT", "ALPHA"]


@dataclass(frozen=True, slots=True)
class RenderPolicySnapshot:
    """Resolved render policy for the native bridge.

    Only ``backend_type`` is consumed Python-side (by ``native/windows_bridge_config.py``).
    ``alpha_mode``/``blend_mode``/``sdf_fragment_variant``/``avoid_fragment_discard``/
    ``pre_blender5_metal_backend`` are carried for the native layer to wire and are
    not read by Python yet.
    """

    platform: str
    backend_type: str | None
    blender_version: tuple[int, int, int] | None
    alpha_mode: RenderAlphaMode
    blend_mode: BlendMode
    sdf_fragment_variant: SdfFragmentVariant
    avoid_fragment_discard: bool
    pre_blender5_metal_backend: bool


_render_policy_snapshot_cache: RenderPolicySnapshot | None = None


def resolve_render_policy_snapshot(
    *,
    platform: str,
    backend_type: str | None,
    blender_version: tuple[int, int, int] | None,
) -> RenderPolicySnapshot:
    """Resolve Web native render policy from lightweight host facts."""

    normalized_platform = platform.lower()
    backend = backend_type.upper() if backend_type is not None else None
    # Blender < 5 on macOS Metal composite with straight alpha; 5+ switched to
    # premultiplied. the render path, blend mode, and SDF variant all follow from
    # this single flag, so nothing else should branch on the version directly.
    pre_blender5_metal = (
        normalized_platform == "darwin"
        and backend == "METAL"
        and blender_version is not None
        and blender_version < (5, 0, 0)
    )
    alpha_mode: RenderAlphaMode = "straight" if pre_blender5_metal else "premultiplied"
    return RenderPolicySnapshot(
        platform=normalized_platform,
        backend_type=backend,
        blender_version=blender_version,
        alpha_mode=alpha_mode,
        blend_mode="ALPHA" if alpha_mode == "straight" else "ALPHA_PREMULT",
        sdf_fragment_variant="mask_clip" if pre_blender5_metal else "default",
        avoid_fragment_discard=pre_blender5_metal,
        pre_blender5_metal_backend=pre_blender5_metal,
    )


def _render_policy_snapshot_is_cacheable(policy: RenderPolicySnapshot) -> bool:
    if policy.backend_type is None:
        return False
    if policy.platform == "darwin" and policy.backend_type == "METAL":
        return policy.blender_version is not None
    return True


def get_render_policy_snapshot() -> RenderPolicySnapshot:
    """Return the current Web native render policy snapshot."""

    global _render_policy_snapshot_cache
    cached = _render_policy_snapshot_cache
    if cached is not None:
        return cached
    policy = resolve_render_policy_snapshot(
        platform=sys.platform,
        backend_type=current_gpu_backend_type(),
        blender_version=current_blender_version(),
    )
    if _render_policy_snapshot_is_cacheable(policy):
        _render_policy_snapshot_cache = policy
    return policy


__all__ = [
    "BlendMode",
    "RenderAlphaMode",
    "RenderPolicySnapshot",
    "SdfFragmentVariant",
    "get_render_policy_snapshot",
    "resolve_render_policy_snapshot",
]
