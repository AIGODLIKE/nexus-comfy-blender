// Target descriptions and name-matching semantics. Public 20+8+9 IDs come
// from the generated module (targets_public.zig, contract.py is the source
// of truth); decorated-name patterns, query aliases, forensic/internal
// anchors, and analysis metadata live only here, keyed by those public IDs.

const std = @import("std");
const public = @import("targets_public.zig");

pub const SymbolKind = enum { public_symbol, function_symbol };

pub const MatchTier = enum {
    public_exact,
    function_exact,
    public_relaxed,
    function_relaxed,
};

pub const SymbolTarget = struct {
    /// Index into public.symbols (0-based) for the 20 bridge symbols.
    public_index: usize,
    /// Up to 3 query aliases (undecorated forms) used by relaxed tiers.
    queries: []const []const u8,
    /// Extra decorated-name tokens used by exact tiers, beyond the target id.
    extra_decorated_tokens: []const []const u8 = &.{},
};

fn q(comptime names: []const []const u8) []const []const u8 {
    return names;
}

// Ordered exactly like public.symbols; one description per public ID.
pub const symbol_targets = [_]SymbolTarget{
    .{ .public_index = 0, .queries = q(&.{ "blender::GPU_context_active_get", "GPU_context_active_get" }) },
    .{ .public_index = 1, .queries = q(&.{ "blender::GPU_framebuffer_active_get", "GPU_framebuffer_active_get" }) },
    .{ .public_index = 2, .queries = q(&.{ "blender::GPU_blend", "GPU_blend" }) },
    .{ .public_index = 3, .queries = q(&.{ "blender::immVertexFormat", "immVertexFormat" }) },
    .{ .public_index = 4, .queries = q(&.{ "blender::GPU_vertformat_attr_add_legacy", "GPU_vertformat_attr_add_legacy" }) },
    .{ .public_index = 5, .queries = q(&.{ "blender::immBindBuiltinProgram", "immBindBuiltinProgram" }) },
    .{ .public_index = 6, .queries = q(&.{ "blender::immUnbindProgram", "immUnbindProgram" }) },
    .{ .public_index = 7, .queries = q(&.{ "blender::GPU_texture_create_2d", "GPU_texture_create_2d" }) },
    .{ .public_index = 8, .queries = q(&.{ "blender::GPU_texture_filter_mode", "GPU_texture_filter_mode" }) },
    .{ .public_index = 9, .queries = q(&.{ "blender::GPU_texture_unbind", "GPU_texture_unbind" }) },
    .{ .public_index = 10, .queries = q(&.{ "blender::GPU_texture_free", "GPU_texture_free" }) },
    .{ .public_index = 11, .queries = q(&.{ "blender::immBindTexture", "immBindTexture" }) },
    .{ .public_index = 12, .queries = q(&.{ "blender::immAttr2f", "immAttr2f" }) },
    .{ .public_index = 13, .queries = q(&.{ "blender::immBegin", "immBegin" }) },
    .{ .public_index = 14, .queries = q(&.{ "blender::immVertex3f", "immVertex3f" }) },
    .{ .public_index = 15, .queries = q(&.{ "blender::immEnd", "immEnd" }) },
    .{ .public_index = 16, .queries = q(&.{ "blender::GPU_depth_test", "GPU_depth_test" }) },
    .{ .public_index = 17, .queries = q(&.{ "blender::GPU_depth_test_get", "GPU_depth_test_get" }) },
    .{ .public_index = 18, .queries = q(&.{"blender::gpu::GPUBackend::get"}), .extra_decorated_tokens = &.{"?get@GPUBackend@gpu@blender"} },
    .{ .public_index = 19, .queries = q(&.{"blender::gpu::VKTexture::init_swapchain"}), .extra_decorated_tokens = &.{"?init_swapchain@VKTexture@gpu@blender"} },
};

pub const ForensicTarget = struct {
    is_data: bool = false,
    id: []const u8,
    queries: []const []const u8,
    /// Minimal raw-name rules replacing the retired undecorated-name
    /// fallback, for anchors that the DIA baseline only reached via DIA
    /// undecoration. Anchored at namespace boundaries.
    extra_decorated_tokens: []const []const u8 = &.{},
};

pub const forensic_targets = [_]ForensicTarget{
    .{ .id = "GPU_texture_format", .queries = q(&.{"GPU_texture_format"}) },
    .{ .id = "GPU_shader_get_builtin_shader", .queries = q(&.{"GPU_shader_get_builtin_shader"}) },
    .{ .id = "pygpu_textureformat_items", .queries = q(&.{"pygpu_textureformat_items"}), .is_data = true },
    // The C++ baseline resolves this anchor in the relaxed public tier via
    // DIA undecorated names. The raw record is always
    // ?init@VKDevice@gpu@blender@... across official samples, so a single
    // anchored token is the documented minimal rule (no demangler).
    .{ .id = "VKDevice_init", .queries = q(&.{"blender::gpu::VKDevice::init"}), .extra_decorated_tokens = &.{"?init@VKDevice@gpu@blender@"} },
};

// ---------------------------------------------------------------------------
// Matching rules
// ---------------------------------------------------------------------------

/// Exact tier: MSVC decorated-name rules anchored at function token and
/// class/namespace boundaries; plain C names use full equality. Matches the
/// target *id* against the raw record name.
pub fn decoratedNameMatches(id: []const u8, extra_tokens: []const []const u8, record_name: []const u8) bool {
    if (std.mem.eql(u8, record_name, id)) return true;
    for (extra_tokens) |token| {
        if (std.mem.startsWith(u8, record_name, token)) return true;
    }
    // MSVC function records begin with ?<token>@. Requiring the token at the
    // record start avoids accepting the same text inside another decorated
    // symbol's template arguments or namespace payload.
    return record_name.len >= id.len + 2 and record_name[0] == '?' and
        std.mem.eql(u8, record_name[1 .. id.len + 1], id) and record_name[id.len + 1] == '@';
}

/// Relaxed tier: full equality with a query, or the function name followed
/// immediately by '(' (prefix decorations and return types tolerated).
pub fn relaxedNameMatches(queries: []const []const u8, record_name: []const u8) bool {
    for (queries) |query| {
        if (std.mem.eql(u8, record_name, query)) return true;
        var search_from: usize = 0;
        while (search_from <= record_name.len) {
            const relative = std.mem.indexOfPos(u8, record_name, search_from, query) orelse break;
            const after = relative + query.len;
            if (after < record_name.len and record_name[after] == '(' and
                (relative == 0 or !isIdentifierByte(record_name[relative - 1]))) return true;
            search_from = relative + 1;
        }
    }
    return false;
}

fn isIdentifierByte(byte: u8) bool {
    return std.ascii.isAlphanumeric(byte) or byte == '_';
}

// ---------------------------------------------------------------------------
// Compile-time coverage checks: every public ID has exactly one description,
// no unknown IDs, no duplicate IDs; forensic/internal anchors are separate.
// ---------------------------------------------------------------------------

comptime {
    if (symbol_targets.len != public.symbols.len) {
        @compileError("symbol target descriptions must cover every public symbol exactly once");
    }
    var seen: [public.symbols.len]bool = .{false} ** public.symbols.len;
    for (symbol_targets, 0..) |target, i| {
        if (target.public_index != i or seen[target.public_index]) {
            @compileError("duplicate or out-of-order public symbol target description");
        }
        seen[target.public_index] = true;
    }
    for (forensic_targets) |target| {
        for (public.symbols) |symbol| {
            if (std.mem.eql(u8, target.id, symbol.name)) {
                @compileError("forensic anchor id collides with a public symbol id");
            }
        }
    }
}

test "decorated matching is anchored to the function token" {
    try std.testing.expect(decoratedNameMatches("GPU_blend", &.{}, "?GPU_blend@blender@@YAXW4GPUBlend@1@@Z"));
    try std.testing.expect(!decoratedNameMatches("GPU_blend", &.{}, "?wrapper@@YAXPEBD@?GPU_blend@blender@@@Z"));
    try std.testing.expect(decoratedNameMatches("ignored", &.{"?get@GPUBackend@gpu@blender"}, "?get@GPUBackend@gpu@blender@@SAPEAV123@XZ"));
    try std.testing.expect(!decoratedNameMatches("ignored", &.{"?get@GPUBackend@gpu@blender"}, "?wrapper@?get@GPUBackend@gpu@blender@@"));
}

test "relaxed matching requires a name boundary" {
    try std.testing.expect(relaxedNameMatches(&.{"GPU_blend"}, "void blender::GPU_blend(blender::GPUBlend)"));
    try std.testing.expect(!relaxedNameMatches(&.{"GPU_blend"}, "void NotGPU_blend(blender::GPUBlend)"));
}
