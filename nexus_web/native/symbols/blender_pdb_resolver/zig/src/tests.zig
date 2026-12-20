// Host-side unit tests and module-wide compile-time checks.

const std = @import("std");

pub const limits = @import("limits.zig");
pub const analysis = @import("analysis.zig");
pub const codeview = @import("codeview.zig");
pub const pe = @import("pe.zig");
pub const msf = @import("msf.zig");
pub const pdb = @import("pdb.zig");
pub const symbols = @import("symbols.zig");
pub const targets = @import("targets.zig");

test "module surface" {
    _ = limits.max_file_size;
    _ = analysis.OffsetResult;
    _ = codeview.SymbolRecord;
    _ = pe.PeImage;
    _ = pe.readRsdsInfo;
    _ = msf.MsfFile;
    _ = pdb.Pdb;
    _ = symbols.TargetResult;
    _ = targets.SymbolTarget;
}

const offsets = @import("offsets.zig");
const constants = @import("constants.zig");
const zydis = @import("zydis.zig");
const tracer = @import("tracer.zig");
const alloc = std.testing.allocator;

const BinaryFixture = struct {
    bytes: [8192]u8 = .{0} ** 8192,
    sections: [2]pe.Section = .{
        .{ .name = .{ '.', 't', 'e', 'x', 't', 0, 0, 0 }, .virtual_address = 0x1000, .virtual_size = 0x1000, .raw_offset = 0, .raw_size = 0x1000, .characteristics = 0x60000020 },
        .{ .name = .{ '.', 'r', 'd', 'a', 't', 'a', 0, 0 }, .virtual_address = 0x2000, .virtual_size = 0x1000, .raw_offset = 0x1000, .raw_size = 0x1000, .characteristics = 0x40000040 },
    },
    ranges: [1]pe.FunctionRange = .{.{ .start = 0x1000, .end = 0x1100 }},

    fn image(self: *BinaryFixture) pe.PeImage {
        return .{ .allocator = alloc, .data = &self.bytes, .sections = &self.sections, .pdata_ranges = &self.ranges, .image_base = 0x140000000 };
    }
    fn put(self: *BinaryFixture, rva: u32, data: []const u8) void {
        @memcpy(self.bytes[rva - 0x1000 ..][0..data.len], data);
    }
    fn int(self: *BinaryFixture, comptime T: type, rva: u32, value: T) void {
        std.mem.writeInt(T, self.bytes[rva - 0x1000 ..][0..@sizeOf(T)], value, .little);
    }
};

test "texture arguments distinguish the new resource handle and reject lost provenance" {
    const bodies = [_][]const u8{
        &.{ 0x44, 0x88, 0x49, 0x2c, 0x44, 0x88, 0x89, 0x38, 1, 0, 0, 0x4c, 0x89, 0x81, 0x48, 1, 0, 0, 0x48, 0x89, 0x91, 0x50, 1, 0, 0, 0xc3 },
        &.{ 0x44, 0x88, 0x41, 0x2c, 0x44, 0x88, 0x81, 0x38, 1, 0, 0, 0x48, 0x89, 0x91, 0x50, 1, 0, 0, 0xc3 },
        // A partial pointer write cannot retain the original 64-bit image argument.
        &.{ 0x44, 0x88, 0x49, 0x2c, 0x44, 0x88, 0x89, 0x38, 1, 0, 0, 0x88, 0xc2, 0x48, 0x89, 0x91, 0x50, 1, 0, 0, 0xc3 },
        // Duplicate independent device fields must remain ambiguous.
        &.{ 0x44, 0x88, 0x49, 0x2c, 0x44, 0x88, 0x89, 0x38, 1, 0, 0, 0x44, 0x88, 0x89, 0x39, 1, 0, 0, 0xc3 },
        // No cross-checking base-field write: reject the device candidate too.
        &.{ 0x44, 0x88, 0x89, 0x38, 1, 0, 0, 0xc3 },
    };
    for (bodies, 0..) |body, index| {
        var fixture: BinaryFixture = .{};
        fixture.put(0x1000, body);
        fixture.ranges[0].end = 0x1000 + @as(u32, @intCast(body.len));
        fixture.put(0x1100, &.{ 0x0f, 0xb6, 0x41, 0x2c, 0xc3 });
        const image = fixture.image();
        var format = analysis.OffsetResult.init("vk_texture_format_offset");
        defer format.deinit(alloc);
        var texture = analysis.OffsetResult.init("vk_texture_image_offset");
        defer texture.deinit(alloc);
        try offsets.resolveVKTextureOffsets(&image, alloc, 0x1000, 0x1100, if (index == 1) .arg3 else .arg4, &format, &texture);
        try std.testing.expectEqual(@as(usize, if (index == 3) 2 else if (index == 4) 0 else 1), format.matches.items.len);
        if (index < 3) try std.testing.expectEqual(@as(u32, 0x138), format.matches.items[0].offset);
        try std.testing.expectEqual(@as(usize, if (index < 2) 1 else 0), texture.matches.items.len);
        if (index < 2) try std.testing.expectEqual(@as(u32, 0x150), texture.matches.items[0].offset);
    }
}

test "implicit writes and narrow sign extension invalidate image pointer provenance" {
    for ([_][]const u8{
        &.{ 0x48, 0x63, 0xd2, 0xc3 },
        &.{ 0x48, 0x99, 0xc3 },
        &.{ 0x88, 0xc6, 0xc3 }, // mov dh,al
        &.{ 0x88, 0x54, 0x24, 0x20, 0x48, 0x8b, 0x54, 0x24, 0x20, 0xc3 }, // narrow spill, wide reload
    }) |body| {
        var fixture: BinaryFixture = .{};
        fixture.put(0x1000, body);
        fixture.ranges[0].end = 0x1000 + @as(u32, @intCast(body.len));
        const image = fixture.image();
        const code = try zydis.decodePrefix(&image, alloc, 0x1000);
        defer alloc.free(code);
        var trace: tracer.ConservativeTrace = .{};
        defer trace.deinit(alloc);
        try tracer.setReg(alloc, &trace.state.regs, zydis.c.ZYDIS_REGISTER_RDX, .{ .kind = .arg2 });
        for (code[0 .. code.len - 1]) |*item| try trace.step(alloc, item);
        try std.testing.expectEqual(tracer.ValueKind.unknown, tracer.getReg(&trace.state.regs, zydis.c.ZYDIS_REGISTER_RDX).kind);
    }
}

test "named format data uses values rather than indices and validates the entire table" {
    for (0..5) |mode| {
        var fixture: BinaryFixture = .{};
        fixture.put(0x2300, "DEPTH24_STENCIL8\x00");
        fixture.put(0x2340, "RGBA8\x00");
        fixture.int(i32, 0x2100, -1);
        fixture.int(u64, 0x2108, 0x140002300);
        fixture.int(i32, 0x2110, 21);
        fixture.int(u64, 0x2118, 0x140002340);
        if (mode == 1) fixture.int(u64, 0x2108, 0x140002340);
        if (mode == 2) fixture.int(u64, 0x2118, 0x140002300);
        if (mode == 3) fixture.int(u64, 0x2128, 0x140003000);
        if (mode == 4) fixture.int(i32, 0x2120, 1);
        const image = fixture.image();
        var result = analysis.ConstantResult.init("texture_format_unorm_8_8_8_8");
        defer result.deinit(alloc);
        try constants.resolveTextureFormatTable(&image, alloc, 0x2100, &result);
        // A duplicate target with a negative invalid value rejects the table.
        try std.testing.expectEqual(@as(usize, if (mode == 0) 1 else 0), result.matches.items.len);
        if (mode == 0) try std.testing.expectEqual(@as(i64, 21), result.matches.items[0].value);
    }
    var fixture: BinaryFixture = .{};
    fixture.put(0x2300, "RGBA8\x00");
    for (0..2) |i| {
        fixture.int(i32, 0x2100 + @as(u32, @intCast(i)) * 16, 12);
        fixture.int(u64, 0x2108 + @as(u32, @intCast(i)) * 16, 0x140002300);
    }
    const image = fixture.image();
    var result = analysis.ConstantResult.init("texture_format_unorm_8_8_8_8");
    defer result.deinit(alloc);
    try constants.resolveTextureFormatTable(&image, alloc, 0x2100, &result);
    try std.testing.expectEqual(@as(usize, 2), result.matches.items.len);
}

test "shader dispatch follows the indexed table rather than an adjacent false start" {
    var fixture: BinaryFixture = .{};
    // cmp ecx,3; jae default; mov eax,ecx; lea rcx,[rip+table]; mov rax,[rcx+rax*8]; ret
    fixture.put(0x1000, &.{ 0x83, 0xf9, 3, 0x73, 0x1b, 0x89, 0xc8, 0x48, 0x8d, 0x0d, 0, 0, 0, 0, 0x48, 0x8b, 0x04, 0xc1, 0xc3 });
    fixture.int(i32, 0x100a, 0x2100 - 0x100e);
    fixture.put(0x2300, "other\x00");
    fixture.put(0x2340, "gpu_shader_3D_image\x00");
    fixture.int(u64, 0x20f8, 0x140002340);
    fixture.int(u64, 0x2100, 0x140002300);
    fixture.int(u64, 0x2108, 0x140002340);
    fixture.int(u64, 0x2110, 0x140002300);
    const image = fixture.image();
    var result = analysis.ConstantResult.init("gpu_shader_3d_image");
    defer result.deinit(alloc);
    try constants.resolveShaderMapping(&image, alloc, 0x1000, &result);
    try std.testing.expectEqual(@as(usize, 1), result.matches.items.len);
    try std.testing.expectEqual(@as(i64, 1), result.matches.items[0].value);
    try std.testing.expectEqual(@as(u32, 0x2100), result.matches.items[0].table_rva);
    result.matches.clearRetainingCapacity();
    fixture.put(0x1000, &.{0x80}); // cmp cl,3 does not bound the full enum.
    try constants.resolveShaderMapping(&image, alloc, 0x1000, &result);
    try std.testing.expectEqual(@as(usize, 0), result.matches.items.len);
    fixture.put(0x1000, &.{0x83});
    fixture.put(0x1005, &.{ 0x88, 0xc8 }); // mov al,cl loses the upper enum bits.
    try constants.resolveShaderMapping(&image, alloc, 0x1000, &result);
    try std.testing.expectEqual(@as(usize, 0), result.matches.items.len);
    fixture.put(0x1005, &.{ 0x89, 0xc8 });
    fixture.int(u64, 0x2110, 0x140003000);
    try constants.resolveShaderMapping(&image, alloc, 0x1000, &result);
    try std.testing.expectEqual(@as(usize, 0), result.matches.items.len);
}

test "short leaf tail wrapper needs no pdata and trailing table is not decoded" {
    var fixture: BinaryFixture = .{};
    fixture.put(0x1100, &.{ 0x31, 0xd2, 0xe9, 0xf9, 0xfe, 0xff, 0xff, 0x0f });
    fixture.put(0x1000, &.{ 0xc3, 0x0f });
    const image = fixture.image();
    const wrapper = try zydis.decodePrefix(&image, alloc, 0x1100);
    defer alloc.free(wrapper);
    try std.testing.expectEqual(@as(usize, 2), wrapper.len);
    try std.testing.expectEqual(@as(?u32, 0x1000), zydis.relativeTarget(&wrapper[1]));
    const function = try zydis.decodePrefix(&image, alloc, 0x1000);
    defer alloc.free(function);
    try std.testing.expectEqual(@as(usize, 1), function.len);
}

test "relative shader dispatch proves the real table and returned case name" {
    var fixture: BinaryFixture = .{};
    // cmp ecx,1; ja default; movsxd rax,ecx; lea rdx,image_base;
    // mov ecx,[rdx+rax*4+table]; add rcx,rdx; jmp rcx
    fixture.put(0x1000, &.{ 0x83, 0xf9, 1, 0x77, 0x60, 0x48, 0x63, 0xc1, 0x48, 0x8d, 0x15, 0, 0, 0, 0, 0x8b, 0x8c, 0x82, 0x00, 0x21, 0, 0, 0x48, 0x03, 0xca, 0xff, 0xe1 });
    fixture.int(i32, 0x100b, -0x100f);
    fixture.put(0x1040, &.{ 0x48, 0x8d, 0x05, 0, 0, 0, 0, 0xc3 });
    fixture.int(i32, 0x1043, 0x2300 - 0x1047);
    fixture.put(0x1050, &.{ 0x48, 0x8d, 0x05, 0, 0, 0, 0, 0xc3 });
    fixture.int(i32, 0x1053, 0x2340 - 0x1057);
    fixture.int(i32, 0x2100, 0x1040);
    fixture.int(i32, 0x2104, 0x1050);
    fixture.put(0x2300, "other\x00");
    fixture.put(0x2340, "gpu_shader_3D_image\x00");
    const image = fixture.image();
    var result = analysis.ConstantResult.init("gpu_shader_3d_image");
    defer result.deinit(alloc);
    try constants.resolveShaderMapping(&image, alloc, 0x1000, &result);
    try std.testing.expectEqual(@as(usize, 1), result.matches.items.len);
    try std.testing.expectEqual(@as(i64, 1), result.matches.items[0].value);
}
