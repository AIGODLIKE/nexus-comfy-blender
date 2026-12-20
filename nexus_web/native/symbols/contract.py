"""Windows Blender internal symbol contract for the Web bridge."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

SCHEMA_VERSION = 3
TARGET_SET = "windows_bridge_route_a_symbols_offsets_constants_v8"
TARGET_SET_ID = 0x4E575242
EXTRACTOR_BUILD_VERSION = "zig-v3"
SEMANTIC_EVIDENCE_STRATEGIES = {
    "offset vk_texture.device_format": "vktexture_argument_store",
    "offset vk_texture.image": "vktexture_argument_store",
    "constant texture_format_unorm_8_8_8_8": "texture_format_named_data",
    "constant gpu_shader_3d_image": "shader_name_dispatch",
}


PINNED_STABLE_CONSTANT_NAMES = frozenset(
    {
        "gpu_blend_alpha_premult",
        "gpu_blend_none",
        "gpu_comp_f32",
        "gpu_depth_none",
        "gpu_fetch_float",
        "gpu_prim_tris",
    }
)


@dataclass(frozen=True, slots=True)
class BlenderBridgeSymbol:
    id: int
    name: str


@dataclass(frozen=True, slots=True)
class BlenderBridgeOffset:
    id: int
    name: str


@dataclass(frozen=True, slots=True)
class BlenderBridgeConstant:
    id: int
    name: str


REQUIRED_SYMBOLS: tuple[BlenderBridgeSymbol, ...] = (
    BlenderBridgeSymbol(1, "GPU_context_active_get"),
    BlenderBridgeSymbol(2, "GPU_framebuffer_active_get"),
    BlenderBridgeSymbol(3, "GPU_blend"),
    BlenderBridgeSymbol(4, "immVertexFormat"),
    BlenderBridgeSymbol(5, "GPU_vertformat_attr_add_legacy"),
    BlenderBridgeSymbol(6, "immBindBuiltinProgram"),
    BlenderBridgeSymbol(7, "immUnbindProgram"),
    BlenderBridgeSymbol(8, "GPU_texture_create_2d"),
    BlenderBridgeSymbol(9, "GPU_texture_filter_mode"),
    BlenderBridgeSymbol(10, "GPU_texture_unbind"),
    BlenderBridgeSymbol(11, "GPU_texture_free"),
    BlenderBridgeSymbol(12, "immBindTexture"),
    BlenderBridgeSymbol(13, "immAttr2f"),
    BlenderBridgeSymbol(14, "immBegin"),
    BlenderBridgeSymbol(15, "immVertex3f"),
    BlenderBridgeSymbol(16, "immEnd"),
    BlenderBridgeSymbol(17, "GPU_depth_test"),
    BlenderBridgeSymbol(18, "GPU_depth_test_get"),
    BlenderBridgeSymbol(19, "GPU_backend_get"),
    # VKTexture::init_swapchain is never called by the bridge at runtime; it is
    # retained as the disassembly anchor the PDB extractor traces to resolve the
    # vk_texture.image / device_format offsets in the pure-Zig resolver.
    BlenderBridgeSymbol(20, "VKTexture_init_swapchain"),
)

REQUIRED_OFFSETS: tuple[BlenderBridgeOffset, ...] = (
    BlenderBridgeOffset(1, "vk_backend.device"),
    BlenderBridgeOffset(2, "vk_device.physical_device"),
    BlenderBridgeOffset(3, "vk_device.device"),
    BlenderBridgeOffset(4, "vk_device.queue_family"),
    BlenderBridgeOffset(5, "vk_device.queue"),
    BlenderBridgeOffset(6, "vk_texture.device_format"),
    BlenderBridgeOffset(7, "vk_texture.image"),
    BlenderBridgeOffset(8, "vk_device.queue_mutex"),
)

REQUIRED_CONSTANTS: tuple[BlenderBridgeConstant, ...] = (
    BlenderBridgeConstant(1, "gpu_comp_f32"),
    BlenderBridgeConstant(2, "gpu_fetch_float"),
    BlenderBridgeConstant(3, "gpu_blend_none"),
    BlenderBridgeConstant(4, "gpu_depth_none"),
    BlenderBridgeConstant(5, "gpu_shader_3d_image"),
    BlenderBridgeConstant(6, "gpu_prim_tris"),
    BlenderBridgeConstant(7, "texture_format_unorm_8_8_8_8"),
    BlenderBridgeConstant(8, "gpu_texture_usage_general"),
    BlenderBridgeConstant(9, "gpu_blend_alpha_premult"),
)

REQUIRED_SYMBOL_NAMES = frozenset(symbol.name for symbol in REQUIRED_SYMBOLS)
REQUIRED_OFFSET_NAMES = frozenset(offset.name for offset in REQUIRED_OFFSETS)
REQUIRED_CONSTANT_NAMES = frozenset(constant.name for constant in REQUIRED_CONSTANTS)
SYMBOL_ID_BY_NAME = {symbol.name: symbol.id for symbol in REQUIRED_SYMBOLS}
OFFSET_ID_BY_NAME = {offset.name: offset.id for offset in REQUIRED_OFFSETS}
CONSTANT_ID_BY_NAME = {constant.name: constant.id for constant in REQUIRED_CONSTANTS}


def required_set_hash() -> int:
    payload = {
        "target_set": TARGET_SET,
        "symbols": [(symbol.id, symbol.name) for symbol in REQUIRED_SYMBOLS],
        "offsets": [(offset.id, offset.name) for offset in REQUIRED_OFFSETS],
        "constants": [(constant.id, constant.name) for constant in REQUIRED_CONSTANTS],
    }
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return int.from_bytes(hashlib.sha256(encoded).digest()[:8], "little")


REQUIRED_SET_HASH = required_set_hash()


def cache_filename(
    *, pdb_guid: str, pdb_age: int, target_set: str = TARGET_SET, extractor_build: str = EXTRACTOR_BUILD_VERSION
) -> str:
    """Return the resolver cache filename for one PDB identity.

    Single source so the CLI resolver and the runtime cache address the same file.
    """

    safe_guid = pdb_guid.strip("{}").replace("-", "").upper()
    return f"{safe_guid}_age{pdb_age}_{target_set}_schema{SCHEMA_VERSION}_{extractor_build}.json"


__all__ = [
    "CONSTANT_ID_BY_NAME",
    "EXTRACTOR_BUILD_VERSION",
    "OFFSET_ID_BY_NAME",
    "REQUIRED_CONSTANT_NAMES",
    "REQUIRED_CONSTANTS",
    "REQUIRED_OFFSET_NAMES",
    "REQUIRED_OFFSETS",
    "REQUIRED_SET_HASH",
    "REQUIRED_SYMBOL_NAMES",
    "REQUIRED_SYMBOLS",
    "SCHEMA_VERSION",
    "SYMBOL_ID_BY_NAME",
    "TARGET_SET",
    "TARGET_SET_ID",
    "BlenderBridgeConstant",
    "BlenderBridgeOffset",
    "BlenderBridgeSymbol",
    "cache_filename",
    "required_set_hash",
]
