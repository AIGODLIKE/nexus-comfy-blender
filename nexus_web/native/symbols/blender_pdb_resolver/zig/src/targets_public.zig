// GENERATED FILE. DO NOT EDIT.
// Source of truth: nexus_web/native/symbols/contract.py
// Regenerate: python tools/generate_targets.py --write
// Gate check:  python tools/generate_targets.py --check

pub const PublicSymbol = struct { id: u16, name: []const u8 };
pub const PublicOffset = struct { id: u16, name: []const u8 };
pub const PublicConstant = struct { id: u16, name: []const u8 };

pub const schema_version: u32 = 3;
pub const target_set: []const u8 = "windows_bridge_route_a_symbols_offsets_constants_v8";
pub const target_set_id: u32 = 0x4E575242;
pub const extractor_build: []const u8 = "zig-v3";
pub const required_set_hash: u64 = 1340499667137254772;

pub const symbols = [_]PublicSymbol{
    .{ .id = 1, .name = "GPU_context_active_get" },
    .{ .id = 2, .name = "GPU_framebuffer_active_get" },
    .{ .id = 3, .name = "GPU_blend" },
    .{ .id = 4, .name = "immVertexFormat" },
    .{ .id = 5, .name = "GPU_vertformat_attr_add_legacy" },
    .{ .id = 6, .name = "immBindBuiltinProgram" },
    .{ .id = 7, .name = "immUnbindProgram" },
    .{ .id = 8, .name = "GPU_texture_create_2d" },
    .{ .id = 9, .name = "GPU_texture_filter_mode" },
    .{ .id = 10, .name = "GPU_texture_unbind" },
    .{ .id = 11, .name = "GPU_texture_free" },
    .{ .id = 12, .name = "immBindTexture" },
    .{ .id = 13, .name = "immAttr2f" },
    .{ .id = 14, .name = "immBegin" },
    .{ .id = 15, .name = "immVertex3f" },
    .{ .id = 16, .name = "immEnd" },
    .{ .id = 17, .name = "GPU_depth_test" },
    .{ .id = 18, .name = "GPU_depth_test_get" },
    .{ .id = 19, .name = "GPU_backend_get" },
    .{ .id = 20, .name = "VKTexture_init_swapchain" },
};

pub const offsets = [_]PublicOffset{
    .{ .id = 1, .name = "vk_backend.device" },
    .{ .id = 2, .name = "vk_device.physical_device" },
    .{ .id = 3, .name = "vk_device.device" },
    .{ .id = 4, .name = "vk_device.queue_family" },
    .{ .id = 5, .name = "vk_device.queue" },
    .{ .id = 6, .name = "vk_texture.device_format" },
    .{ .id = 7, .name = "vk_texture.image" },
    .{ .id = 8, .name = "vk_device.queue_mutex" },
};

pub const constants = [_]PublicConstant{
    .{ .id = 1, .name = "gpu_comp_f32" },
    .{ .id = 2, .name = "gpu_fetch_float" },
    .{ .id = 3, .name = "gpu_blend_none" },
    .{ .id = 4, .name = "gpu_depth_none" },
    .{ .id = 5, .name = "gpu_shader_3d_image" },
    .{ .id = 6, .name = "gpu_prim_tris" },
    .{ .id = 7, .name = "texture_format_unorm_8_8_8_8" },
    .{ .id = 8, .name = "gpu_texture_usage_general" },
    .{ .id = 9, .name = "gpu_blend_alpha_premult" },
};
