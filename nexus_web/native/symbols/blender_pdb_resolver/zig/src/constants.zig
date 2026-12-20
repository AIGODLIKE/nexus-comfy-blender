// Constant inference strategies: pinned enums with call-site validation,
// usage-mask unions, and string-table/string-mapping resolution, plus the
// constant orchestration entry point and contract-ordered diagnostics.

const std = @import("std");
const analysis = @import("analysis.zig");
const pe_mod = @import("pe.zig");
const symbols = @import("symbols.zig");
const tracer = @import("tracer.zig");
const zydis = @import("zydis.zig");

const c = zydis.c;

const AnalysisError = analysis.AnalysisError;
const ConstantMatch = analysis.ConstantMatch;
const ConstantResult = analysis.ConstantResult;
const setBinaryConstant = analysis.setBinaryConstant;
const requiredRva = analysis.requiredRva;
const findConstantResult = analysis.findConstantResult;

// ---------------------------------------------------------------------------
// Constant strategies
// ---------------------------------------------------------------------------

fn containsValue(values: []const i64, expected: i64) bool {
    for (values) |v| {
        if (v == expected) return true;
    }
    return false;
}

fn isContiguousLowBitMask(value: i64) bool {
    if (value <= 0 or value > 0xFFFF) return false;
    const mask: u64 = @intCast(value);
    return (mask & (mask + 1)) == 0;
}

fn resolveVertexFormatConstants(
    image: *const pe_mod.PeImage,
    allocator: std.mem.Allocator,
    symbol_results: []const symbols.TargetResult,
    constant_results: []ConstantResult,
) AnalysisError!void {
    const target_rva = requiredRva(image, symbol_results, "GPU_vertformat_attr_add_legacy") orelse return;
    const sites = tracer.findRel32CallSites(image, allocator, target_rva) catch |err| switch (err) {
        error.OutOfMemory => return error.OutOfMemory,
        else => return,
    };
    defer allocator.free(sites);
    for (sites) |site| {
        var args = (try tracer.traceArgumentsAtCall(image, allocator, site)) orelse continue;
        defer args.values.deinit(allocator);
        const comp_arg = args.values.get(3) orelse continue;
        const fetch_arg = args.values.get(5) orelse continue;
        var comp: i64 = 0;
        var fetch: i64 = 0;
        if (tracer.isKnownImmediate(comp_arg, &comp) and tracer.isKnownImmediate(fetch_arg, &fetch) and comp == 6 and fetch == 0) {
            if (findConstantResult(constant_results, "gpu_comp_f32")) |r| try setBinaryConstant(r, allocator, .{ .value = comp, .strategy = "pinned_stable_enum", .function_name = "GPU_vertformat_attr_add_legacy", .function_rva = target_rva, .instruction_rva = 0, .call_rva = site.call_rva, .candidate_count = sites.len });
            if (findConstantResult(constant_results, "gpu_fetch_float")) |r| try setBinaryConstant(r, allocator, .{ .value = fetch, .strategy = "pinned_stable_enum", .function_name = "GPU_vertformat_attr_add_legacy", .function_rva = target_rva, .instruction_rva = 0, .call_rva = site.call_rva, .candidate_count = sites.len });
            return;
        }
    }
}

const ExpectedArgumentConstant = struct {
    constant_id: []const u8,
    function_id: []const u8,
    arg_index: u8,
    expected_value: i64,
};

fn resolveExpectedArgumentConstant(
    image: *const pe_mod.PeImage,
    allocator: std.mem.Allocator,
    symbol_results: []const symbols.TargetResult,
    constant_results: []ConstantResult,
    expected: ExpectedArgumentConstant,
) AnalysisError!void {
    const target_rva = requiredRva(image, symbol_results, expected.function_id) orelse return;
    var collected = try tracer.collectImmediateArgumentValues(image, allocator, target_rva, expected.arg_index);
    defer collected.deinit(allocator);
    if (!containsValue(collected.values, expected.expected_value) or collected.sites.len == 0) return;
    if (findConstantResult(constant_results, expected.constant_id)) |r| try setBinaryConstant(r, allocator, .{
        .value = expected.expected_value,
        .strategy = "pinned_stable_enum",
        .function_name = expected.function_id,
        .function_rva = target_rva,
        .instruction_rva = 0,
        .call_rva = collected.sites[0].call_rva,
        .candidate_count = collected.values.len,
    });
}

fn resolveTextureUsageGeneral(
    image: *const pe_mod.PeImage,
    allocator: std.mem.Allocator,
    symbol_results: []const symbols.TargetResult,
    constant_results: []ConstantResult,
) AnalysisError!void {
    const target_rva = requiredRva(image, symbol_results, "GPU_texture_create_2d") orelse return;
    var collected = try tracer.collectImmediateArgumentValues(image, allocator, target_rva, 6);
    defer collected.deinit(allocator);
    var combined: i64 = 0;
    for (collected.values) |value| {
        if (value >= 0 and value < 0x10000) combined |= value;
    }
    var combined_index: ?usize = null;
    for (collected.values, 0..) |value, i| {
        if (value == combined) {
            combined_index = i;
            break;
        }
    }
    if (!isContiguousLowBitMask(combined) or combined_index == null or collected.sites.len == 0) return;
    const call_rva = if (combined_index.? < collected.sites.len) collected.sites[combined_index.?].call_rva else collected.sites[0].call_rva;
    if (findConstantResult(constant_results, "gpu_texture_usage_general")) |r| try setBinaryConstant(r, allocator, .{ .value = combined, .strategy = "usage_mask_call_argument_union", .function_name = "GPU_texture_create_2d", .function_rva = target_rva, .instruction_rva = 0, .call_rva = call_rva, .candidate_count = 1 });
}

// ---------------------------------------------------------------------------
// String-table / string-mapping strategies
// ---------------------------------------------------------------------------

fn addressTarget(item: *const zydis.DecodedInstruction, operand: *const c.ZydisDecodedOperand) ?u32 {
    if (!tracer.isMemoryOperand(operand) or operand.payload.mem.base != c.ZYDIS_REGISTER_RIP) return null;
    const target = @as(i64, item.rva) + item.instruction.length + operand.payload.mem.disp.value;
    if (target < 0 or target > std.math.maxInt(u32)) return null;
    return @intCast(target);
}

fn readableTableEntry(image: *const pe_mod.PeImage, rva: u32, size: u32, allow_code: bool) bool {
    const section = image.sectionForRva(rva) orelse return false;
    if (!section.isReadable() or (!allow_code and section.isExecutable())) return false;
    return @as(u64, rva) + size <= @as(u64, section.virtual_address) + section.raw_size;
}

fn validName(image: *const pe_mod.PeImage, rva: u32) bool {
    if (!image.isRdataRva(rva) or image.isExecutableRva(rva)) return false;
    for (0..128) |i| {
        const at = std.math.add(u32, rva, @intCast(i)) catch return false;
        if (!readableTableEntry(image, at, 1, false)) return false;
        const bytes = image.readRvaBytes(at, 1) catch return false;
        if (bytes[0] == 0) return i > 0;
        if (bytes[0] < 32 or bytes[0] > 126) return false;
    }
    return false;
}

fn appendEvidence(result: *ConstantResult, allocator: std.mem.Allocator, evidence: analysis.BinaryConstantEvidence) AnalysisError!void {
    var temporary = ConstantResult.init(result.id);
    defer temporary.deinit(allocator);
    try setBinaryConstant(&temporary, allocator, evidence);
    try result.matches.append(allocator, temporary.matches.items[0]);
    result.diagnostic = temporary.diagnostic;
}

pub fn resolveTextureFormatTable(image: *const pe_mod.PeImage, allocator: std.mem.Allocator, table: u32, result: *ConstantResult) AnalysisError!void {
    if (!image.isRdataRva(table) or image.isExecutableRva(table) or table % 8 != 0) return;
    var found: std.ArrayList(analysis.BinaryConstantEvidence) = .empty;
    defer found.deinit(allocator);
    for (0..256) |i| {
        const entry = std.math.add(u32, table, @as(u32, @intCast(i)) * 16) catch return;
        if (!readableTableEntry(image, entry, 16, false)) return;
        const value = image.readRvaI32(entry) catch return;
        const pointer = image.readRvaU64(entry + 8) catch return;
        if (pointer == 0) {
            if (value != 0 or i == 0) return;
            for (found.items) |hit| {
                var evidence = hit;
                evidence.table_entries = @intCast(i);
                try appendEvidence(result, allocator, evidence);
            }
            return;
        }
        const name = image.vaToRva(pointer);
        if (name == 0 or !validName(image, name)) return;
        if (image.asciiEquals(name, "RGBA8")) {
            if (value < 0 or value > 255) return;
            try found.append(allocator, .{ .value = value, .strategy = "texture_format_named_data", .function_name = "pygpu_textureformat_items", .function_rva = 0, .instruction_rva = entry, .call_rva = 0, .candidate_count = 1, .string_rva = name, .table_rva = table });
        }
    }
}

fn returnedName(image: *const pe_mod.PeImage, allocator: std.mem.Allocator, start: u32, end: u32) AnalysisError!?u32 {
    const code = zydis.decodeRange(image, allocator, start, @min(end, std.math.add(u32, start, 32) catch return null), 32, true) catch |err| switch (err) {
        error.OutOfMemory => return error.OutOfMemory,
        else => return null,
    };
    defer allocator.free(code);
    if (code.len == 0 or code[code.len - 1].instruction.mnemonic != c.ZYDIS_MNEMONIC_RET) return null;
    var name: ?u32 = null;
    for (code) |*item| {
        if (item.instruction.mnemonic == c.ZYDIS_MNEMONIC_CALL or item.instruction.mnemonic == c.ZYDIS_MNEMONIC_JMP or item.instruction.meta.category == c.ZYDIS_CATEGORY_COND_BR) return null;
        for (item.operands[0..item.instruction.operand_count]) |operand| {
            if (operand.type != c.ZYDIS_OPERAND_TYPE_REGISTER or operand.actions & 0xA == 0 or tracer.canonicalRegister(operand.payload.reg.value) != c.ZYDIS_REGISTER_RAX) continue;
            if (item.instruction.mnemonic != c.ZYDIS_MNEMONIC_LEA or item.instruction.operand_count_visible != 2) return null;
            name = addressTarget(item, &item.operands[1]) orelse return null;
        }
    }
    return name;
}

fn appendMapping(image: *const pe_mod.PeImage, allocator: std.mem.Allocator, function: u32, instruction: u32, table: u32, base: ?u32, count: u32, result: *ConstantResult) AnalysisError!void {
    const range = image.exactFunctionRange(function) orelse return;
    if (count == 0 or count > 256) return;
    var found: std.ArrayList(analysis.BinaryConstantEvidence) = .empty;
    defer found.deinit(allocator);
    for (0..count) |index| {
        const entry = std.math.add(u32, table, @as(u32, @intCast(index)) * (if (base != null) @as(u32, 4) else 8)) catch return;
        if (!readableTableEntry(image, entry, if (base != null) 4 else 8, base != null)) return;
        const name = if (base) |target_base| blk: {
            const relative = image.readRvaI32(entry) catch return;
            const target = @as(i64, target_base) + relative;
            if (target < range.start or target >= range.end) return;
            break :blk (try returnedName(image, allocator, @intCast(target), range.end)) orelse return;
        } else blk: {
            const pointer = image.readRvaU64(entry) catch return;
            const rva = image.vaToRva(pointer);
            if (rva == 0 or !validName(image, rva)) return;
            break :blk rva;
        };
        if (image.asciiEquals(name, "gpu_shader_3D_image")) try found.append(allocator, .{ .value = @intCast(index), .strategy = "shader_name_dispatch", .function_name = "GPU_shader_get_builtin_shader", .function_rva = function, .instruction_rva = instruction, .call_rva = 0, .candidate_count = 1, .string_rva = name, .table_rva = table, .table_entries = count });
    }
    for (found.items) |evidence| try appendEvidence(result, allocator, evidence);
}

const IndexedShaderTable = struct {
    table: u32,
    base: u32,
    count: u32,
    scale: u8,
    register: c.ZydisRegister,
    bits: u16,
};

fn indexedShaderTable(item: *const zydis.DecodedInstruction, trace: *const tracer.ConservativeTrace, addresses: *const std.AutoHashMapUnmanaged(c.ZydisRegister, u32), count: u32) ?IndexedShaderTable {
    if (item.instruction.operand_count_visible != 2) return null;
    if (item.instruction.mnemonic != c.ZYDIS_MNEMONIC_MOV and item.instruction.mnemonic != c.ZYDIS_MNEMONIC_MOVSXD) return null;
    const dst = &item.operands[0];
    const src = &item.operands[1];
    if (!tracer.isRegisterOperand(dst) or !tracer.isMemoryOperand(src)) return null;
    const memory = src.payload.mem;
    const base = addresses.get(tracer.canonicalRegister(memory.base)) orelse return null;
    const argument = tracer.getReg(&trace.state.regs, memory.index);
    if (argument.kind != .arg3 or argument.known_bits < 32) return null;
    const table = @as(i64, base) + memory.disp.value;
    if (table < 0 or table > std.math.maxInt(u32)) return null;
    return .{ .table = @intCast(table), .base = base, .count = count, .scale = memory.scale, .register = tracer.canonicalRegister(dst.payload.reg.value), .bits = src.size };
}

fn isPointerReturn(code: []const zydis.DecodedInstruction, index: usize, load: IndexedShaderTable) bool {
    if (load.scale != 8 or load.bits != 64 or load.register != c.ZYDIS_REGISTER_RAX) return false;
    if (code[code.len - 1].instruction.mnemonic != c.ZYDIS_MNEMONIC_RET) return false;
    for (code[index + 1 .. code.len - 1]) |*tail| {
        if (tail.instruction.mnemonic != c.ZYDIS_MNEMONIC_ADD or !tracer.isRegisterOperand(&tail.operands[0]) or tail.operands[0].payload.reg.value != c.ZYDIS_REGISTER_RSP or !tracer.isImmediateOperand(&tail.operands[1])) return false;
    }
    return true;
}

fn isRelativeDispatch(code: []const zydis.DecodedInstruction, index: usize, load: IndexedShaderTable) bool {
    if (load.scale != 4 or load.bits != 32 or index + 2 >= code.len) return false;
    const add = &code[index + 1];
    const jump = &code[index + 2];
    const memory = code[index].operands[1].payload.mem;
    if (add.instruction.mnemonic != c.ZYDIS_MNEMONIC_ADD or !tracer.isRegisterOperand(&add.operands[0]) or !tracer.isRegisterOperand(&add.operands[1])) return false;
    if (tracer.canonicalRegister(add.operands[0].payload.reg.value) != load.register or tracer.canonicalRegister(add.operands[1].payload.reg.value) != tracer.canonicalRegister(memory.base)) return false;
    return jump.instruction.mnemonic == c.ZYDIS_MNEMONIC_JMP and tracer.isRegisterOperand(&jump.operands[0]) and tracer.canonicalRegister(jump.operands[0].payload.reg.value) == load.register;
}

fn shaderRangeCount(code: []const zydis.DecodedInstruction, index: usize, trace: *const tracer.ConservativeTrace) ?u32 {
    if (index == 0) return null;
    const compare = &code[index - 1];
    const branch = &code[index];
    if (compare.instruction.mnemonic != c.ZYDIS_MNEMONIC_CMP or !tracer.isRegisterOperand(&compare.operands[0]) or !tracer.isImmediateOperand(&compare.operands[1])) return null;
    const argument = tracer.getReg(&trace.state.regs, compare.operands[0].payload.reg.value);
    if (compare.operands[0].size < 32 or argument.kind != .arg3 or argument.known_bits < 32) return null;
    const target = zydis.relativeTarget(branch) orelse return null;
    if (target <= code[code.len - 1].rva) return null;
    const value = tracer.immediateValue(&compare.operands[1]);
    if (value <= 0 or value > 255) return null;
    return switch (branch.instruction.mnemonic) {
        c.ZYDIS_MNEMONIC_JNBE => @intCast(value + 1),
        c.ZYDIS_MNEMONIC_JNB => @intCast(value),
        else => null,
    };
}

fn updateShaderAddresses(allocator: std.mem.Allocator, item: *const zydis.DecodedInstruction, addresses: *std.AutoHashMapUnmanaged(c.ZydisRegister, u32)) AnalysisError!void {
    for (item.operands[0..item.instruction.operand_count]) |operand| {
        if (operand.type == c.ZYDIS_OPERAND_TYPE_REGISTER and operand.actions & 0xA != 0) _ = addresses.remove(tracer.canonicalRegister(operand.payload.reg.value));
    }
    if (item.instruction.mnemonic == c.ZYDIS_MNEMONIC_LEA and tracer.isRegisterOperand(&item.operands[0])) {
        if (addressTarget(item, &item.operands[1])) |address| try addresses.put(allocator, tracer.canonicalRegister(item.operands[0].payload.reg.value), address);
    }
}

pub fn resolveShaderMapping(image: *const pe_mod.PeImage, allocator: std.mem.Allocator, function: u32, result: *ConstantResult) AnalysisError!void {
    const code = zydis.decodePrefix(image, allocator, function) catch |err| switch (err) {
        error.OutOfMemory => return error.OutOfMemory,
        else => return,
    };
    defer allocator.free(code);
    var trace: tracer.ConservativeTrace = .{};
    defer trace.deinit(allocator);
    try tracer.setReg(allocator, &trace.state.regs, c.ZYDIS_REGISTER_RCX, .{ .kind = .arg3 });
    var addresses: std.AutoHashMapUnmanaged(c.ZydisRegister, u32) = .empty;
    defer addresses.deinit(allocator);
    var count: ?u32 = null;
    for (code, 0..) |*item, i| {
        if (shaderRangeCount(code, i, &trace)) |bounded| {
            count = bounded;
            continue;
        }
        if (count) |bounded| {
            if (indexedShaderTable(item, &trace, &addresses, bounded)) |load| {
                if (isPointerReturn(code, i, load)) {
                    try appendMapping(image, allocator, function, item.rva, load.table, null, bounded, result);
                    return;
                }
                if (isRelativeDispatch(code, i, load)) {
                    try appendMapping(image, allocator, function, item.rva, load.table, load.base, bounded, result);
                    return;
                }
            }
        }
        try updateShaderAddresses(allocator, item, &addresses);
        try trace.step(allocator, item);
    }
}

fn resolveShaderConstant(image: *const pe_mod.PeImage, allocator: std.mem.Allocator, root: u32, result: *ConstantResult) AnalysisError!void {
    const Entry = struct { rva: u32, depth: u8 };
    var queue: std.ArrayList(Entry) = .empty;
    defer queue.deinit(allocator);
    var visited: std.AutoHashMapUnmanaged(u32, void) = .empty;
    defer visited.deinit(allocator);
    try queue.append(allocator, .{ .rva = root, .depth = 0 });
    var index: usize = 0;
    while (index < queue.items.len and index < 64) : (index += 1) {
        const entry = queue.items[index];
        if (visited.contains(entry.rva)) continue;
        try visited.put(allocator, entry.rva, {});
        const before = result.matches.items.len;
        try resolveShaderMapping(image, allocator, entry.rva, result);
        if (result.matches.items.len != before or entry.depth >= 2) continue;
        const code = zydis.decodePrefix(image, allocator, entry.rva) catch |err| switch (err) {
            error.OutOfMemory => return error.OutOfMemory,
            else => continue,
        };
        defer allocator.free(code);
        var trace: tracer.ConservativeTrace = .{};
        defer trace.deinit(allocator);
        try tracer.setReg(allocator, &trace.state.regs, c.ZYDIS_REGISTER_RCX, .{ .kind = .arg3 });
        for (code) |*item| {
            if ((item.instruction.mnemonic == c.ZYDIS_MNEMONIC_CALL or item.instruction.mnemonic == c.ZYDIS_MNEMONIC_JMP) and tracer.getReg(&trace.state.regs, c.ZYDIS_REGISTER_RCX).kind == .arg3) {
                if (zydis.relativeTarget(item)) |target| if (image.isExecutableRva(target) and queue.items.len < 64) try queue.append(allocator, .{ .rva = target, .depth = entry.depth + 1 });
            }
            try trace.step(allocator, item);
        }
    }
}

fn resolveStringMappedConstants(image: *const pe_mod.PeImage, allocator: std.mem.Allocator, forensic_results: []const symbols.TargetResult, constant_results: []ConstantResult) AnalysisError!void {
    for (forensic_results) |*anchor| {
        if (anchor.matches.items.len != 1) continue;
        const rva = anchor.matches.items[0].rva;
        if (std.mem.eql(u8, anchor.id, "pygpu_textureformat_items")) {
            try resolveTextureFormatTable(image, allocator, rva, findConstantResult(constant_results, "texture_format_unorm_8_8_8_8").?);
        } else if (std.mem.eql(u8, anchor.id, "GPU_shader_get_builtin_shader")) {
            try resolveShaderConstant(image, allocator, rva, findConstantResult(constant_results, "gpu_shader_3d_image").?);
        }
    }
}

// ---------------------------------------------------------------------------
// Constant orchestration
// ---------------------------------------------------------------------------

pub fn resolveBinaryConstants(
    image: *const pe_mod.PeImage,
    allocator: std.mem.Allocator,
    symbol_results: []const symbols.TargetResult,
    forensic_results: []const symbols.TargetResult,
    constant_results: []ConstantResult,
) AnalysisError!void {
    try resolveVertexFormatConstants(image, allocator, symbol_results, constant_results);
    try resolveExpectedArgumentConstant(image, allocator, symbol_results, constant_results, .{ .constant_id = "gpu_blend_none", .function_id = "GPU_blend", .arg_index = 1, .expected_value = 0 });
    try resolveExpectedArgumentConstant(image, allocator, symbol_results, constant_results, .{ .constant_id = "gpu_blend_alpha_premult", .function_id = "GPU_blend", .arg_index = 1, .expected_value = 2 });
    try resolveExpectedArgumentConstant(image, allocator, symbol_results, constant_results, .{ .constant_id = "gpu_depth_none", .function_id = "GPU_depth_test", .arg_index = 1, .expected_value = 0 });
    try resolveExpectedArgumentConstant(image, allocator, symbol_results, constant_results, .{ .constant_id = "gpu_prim_tris", .function_id = "immBegin", .arg_index = 1, .expected_value = 2 });
    try resolveTextureUsageGeneral(image, allocator, symbol_results, constant_results);
    try resolveStringMappedConstants(image, allocator, forensic_results, constant_results);
}

// ---------------------------------------------------------------------------
// Constant diagnostics (contract-ordered metadata, mirroring baseline)
// ---------------------------------------------------------------------------

const ConstantTargetMeta = struct {
    id: []const u8,
    source_function: []const u8,
    source_param_index: u32,
    expected_enum: []const u8,
    resolved_type_chain: []const []const u8,
    member: []const u8,
};

const constant_target_meta = [_]ConstantTargetMeta{
    .{ .id = "gpu_comp_f32", .source_function = "GPU_vertformat_attr_add_legacy", .source_param_index = 3, .expected_enum = "blender::GPUVertCompType", .resolved_type_chain = &.{}, .member = "GPU_COMP_F32" },
    .{ .id = "gpu_fetch_float", .source_function = "GPU_vertformat_attr_add_legacy", .source_param_index = 5, .expected_enum = "blender::GPUVertFetchMode", .resolved_type_chain = &.{}, .member = "GPU_FETCH_FLOAT" },
    .{ .id = "gpu_blend_none", .source_function = "GPU_blend", .source_param_index = 1, .expected_enum = "blender::GPUBlend", .resolved_type_chain = &.{}, .member = "GPU_BLEND_NONE" },
    .{ .id = "gpu_depth_none", .source_function = "GPU_depth_test", .source_param_index = 1, .expected_enum = "blender::GPUDepthTest", .resolved_type_chain = &.{}, .member = "GPU_DEPTH_NONE" },
    .{ .id = "gpu_shader_3d_image", .source_function = "immBindBuiltinProgram", .source_param_index = 1, .expected_enum = "blender::GPUBuiltinShader", .resolved_type_chain = &.{}, .member = "GPU_SHADER_3D_IMAGE" },
    .{ .id = "gpu_prim_tris", .source_function = "immBegin", .source_param_index = 1, .expected_enum = "blender::GPUPrimType", .resolved_type_chain = &.{}, .member = "GPU_PRIM_TRIS" },
    .{ .id = "texture_format_unorm_8_8_8_8", .source_function = "GPU_texture_create_2d", .source_param_index = 5, .expected_enum = "blender::gpu::TextureFormat", .resolved_type_chain = &.{}, .member = "UNORM_8_8_8_8" },
    .{ .id = "gpu_texture_usage_general", .source_function = "GPU_texture_create_2d", .source_param_index = 6, .expected_enum = "blender::eGPUTextureUsage", .resolved_type_chain = &.{}, .member = "GPU_TEXTURE_USAGE_GENERAL" },
    .{ .id = "gpu_blend_alpha_premult", .source_function = "GPU_blend", .source_param_index = 1, .expected_enum = "blender::GPUBlend", .resolved_type_chain = &.{}, .member = "GPU_BLEND_ALPHA_PREMULT" },
};

pub fn initializeConstantResults(results: []ConstantResult) void {
    for (constant_target_meta) |meta| {
        if (findConstantResult(results, meta.id)) |r| {
            r.diagnostic = .{
                .source_function = meta.source_function,
                .source_param_index = meta.source_param_index,
                .expected_enum = meta.expected_enum,
                .resolved_type_chain = meta.resolved_type_chain,
                .member = meta.member,
                .status = "not_evaluated",
                .message = "constant was not evaluated",
            };
        }
    }
}
