// Field-offset inference strategies: VKTexture store tracing, VKDevice
// pinned-layout write coverage, and VKBackend scored field access, plus the
// offset orchestration entry point.

const std = @import("std");
const analysis = @import("analysis.zig");
const pe_mod = @import("pe.zig");
const symbols = @import("symbols.zig");
const tracer = @import("tracer.zig");
const zydis = @import("zydis.zig");

const c = zydis.c;

const AnalysisError = analysis.AnalysisError;
const OffsetMatch = analysis.OffsetMatch;
const OffsetResult = analysis.OffsetResult;
const makeOffsetMatch = analysis.makeOffsetMatch;
const setBinaryOffset = analysis.setBinaryOffset;
const requiredRva = analysis.requiredRva;
const findOffsetResult = analysis.findOffsetResult;
const uniqueExecutableRva = analysis.uniqueExecutableRva;

// ---------------------------------------------------------------------------
// VKTexture offsets (vk_texture.device_format, vk_texture.image)
// ---------------------------------------------------------------------------

fn formatArgument(name: []const u8) ?tracer.ValueKind {
    if (std.mem.eql(u8, name, "?init_swapchain@VKTexture@gpu@blender@@IEAAXPEAUVkImage_T@@W4TextureFormat@23@@Z")) return .arg3;
    if (std.mem.eql(u8, name, "?init_swapchain@VKTexture@gpu@blender@@IEAAXPEAUVkImage_T@@_KW4TextureFormat@23@@Z")) return .arg4;
    return null;
}

fn textureBaseFormat(image: *const pe_mod.PeImage, allocator: std.mem.Allocator, getter_rva: u32) AnalysisError!?u32 {
    const code = zydis.decodePrefix(image, allocator, getter_rva) catch |err| switch (err) {
        error.OutOfMemory => return error.OutOfMemory,
        else => return null,
    };
    defer allocator.free(code);
    if (code.len != 2 or code[1].instruction.mnemonic != c.ZYDIS_MNEMONIC_RET) return null;
    const item = &code[0];
    if (item.instruction.mnemonic != c.ZYDIS_MNEMONIC_MOVZX or item.instruction.operand_count_visible != 2) return null;
    const dst = &item.operands[0];
    const src = &item.operands[1];
    if (!tracer.isRegisterOperand(dst) or tracer.canonicalRegister(dst.payload.reg.value) != c.ZYDIS_REGISTER_RAX or !tracer.isMemoryOperand(src) or src.size != 8 or src.payload.mem.base != c.ZYDIS_REGISTER_RCX or src.payload.mem.index != c.ZYDIS_REGISTER_NONE) return null;
    return tracer.memoryDisplacementOrZero(src);
}

fn appendDistinct(result: *OffsetResult, allocator: std.mem.Allocator, match: OffsetMatch) AnalysisError!void {
    for (result.matches.items) |old| if (old.offset == match.offset) return;
    if (result.matches.items.len < 64) try result.matches.append(allocator, match);
}

pub fn resolveVKTextureOffsets(image: *const pe_mod.PeImage, allocator: std.mem.Allocator, function_rva: u32, getter_rva: u32, format_kind: tracer.ValueKind, format_result: *OffsetResult, image_result: *OffsetResult) AnalysisError!void {
    const base = (try textureBaseFormat(image, allocator, getter_rva)) orelse return;
    const code = zydis.decodePrefix(image, allocator, function_rva) catch |err| switch (err) {
        error.OutOfMemory => return error.OutOfMemory,
        else => return,
    };
    defer allocator.free(code);
    var trace: tracer.ConservativeTrace = .{};
    defer trace.deinit(allocator);
    try tracer.setReg(allocator, &trace.state.regs, c.ZYDIS_REGISTER_RCX, .{ .kind = .this });
    try tracer.setReg(allocator, &trace.state.regs, c.ZYDIS_REGISTER_RDX, .{ .kind = .arg2 });
    try tracer.setReg(allocator, &trace.state.regs, c.ZYDIS_REGISTER_R8, .{ .kind = .arg3 });
    try tracer.setReg(allocator, &trace.state.regs, c.ZYDIS_REGISTER_R9, .{ .kind = .arg4 });
    var base_written = false;
    for (code) |*item| {
        if (item.instruction.mnemonic == c.ZYDIS_MNEMONIC_MOV and item.instruction.operand_count_visible == 2) {
            const dst = &item.operands[0];
            const src = &item.operands[1];
            if (tracer.isMemoryOperand(dst) and tracer.isRegisterOperand(src) and dst.payload.mem.index == c.ZYDIS_REGISTER_NONE and tracer.getReg(&trace.state.regs, dst.payload.mem.base).kind == .this) {
                if (tracer.memoryDisplacementOrZero(dst)) |disp| {
                    const kind = tracer.getReg(&trace.state.regs, src.payload.reg.value).kind;
                    if (disp < 0x1000 and kind == format_kind and dst.size == 8 and src.size == 8) {
                        if (disp == base) {
                            base_written = true;
                        } else {
                            var match = makeOffsetMatch("device_format_", disp, "vktexture_argument_store", function_rva, item.rva, 1);
                            match.base_offset = base;
                            match.base_function_rva = getter_rva;
                            match.store_bits = 8;
                            match.parameter_index = if (format_kind == .arg3) 3 else 4;
                            try appendDistinct(format_result, allocator, match);
                        }
                    } else if (disp < 0x1000 and kind == .arg2 and dst.size == 64 and src.size == 64) {
                        var match = makeOffsetMatch("image", disp, "vktexture_argument_store", function_rva, item.rva, 1);
                        match.base_offset = base;
                        match.base_function_rva = getter_rva;
                        match.store_bits = 64;
                        match.parameter_index = 2;
                        try appendDistinct(image_result, allocator, match);
                    }
                }
            }
        }
        try trace.step(allocator, item);
    }
    if (!base_written) {
        format_result.matches.clearRetainingCapacity();
        image_result.matches.clearRetainingCapacity();
    }
}

// ---------------------------------------------------------------------------
// VKDevice offsets (5 pinned layout fields, write-coverage confirmed)
// ---------------------------------------------------------------------------

fn memoryBaseHasKind(operand: *const c.ZydisDecodedOperand, regs: *const tracer.RegisterMap, expected: tracer.ValueKind, extra_displacement: ?*u32) bool {
    if (!tracer.isMemoryOperand(operand)) return false;
    const base = tracer.getReg(regs, operand.payload.mem.base);
    if (base.kind != expected) return false;
    if (extra_displacement) |out| out.* = base.displacement;
    return true;
}

fn markStoreCoverage(item: *const zydis.DecodedInstruction, operand: *const c.ZydisDecodedOperand, regs: *const tracer.RegisterMap, allocator: std.mem.Allocator, writes: *std.AutoHashMapUnmanaged(u32, u32)) AnalysisError!void {
    if (!memoryBaseHasKind(operand, regs, .this, null)) return;
    const disp = tracer.memoryDisplacementOrZero(operand) orelse return;
    if (disp >= 0x80) return;
    try writes.put(allocator, disp, item.rva);
    if (operand.size >= 128 and disp + 8 < 0x80) {
        try writes.put(allocator, disp + 8, item.rva);
    }
}

fn resolveVKDeviceOffsets(image: *const pe_mod.PeImage, allocator: std.mem.Allocator, function_rva: u32) AnalysisError!?[5]OffsetMatch {
    const decoded = zydis.decodeFunction(image, allocator, function_rva, 32768, false) catch |err| switch (err) {
        error.OutOfMemory => return error.OutOfMemory,
        else => return null,
    };
    defer allocator.free(decoded);
    var regs: tracer.RegisterMap = .empty;
    defer regs.deinit(allocator);
    var stack: tracer.StackMap = .empty;
    defer stack.deinit(allocator);
    try tracer.setReg(allocator, &regs, c.ZYDIS_REGISTER_RCX, .{ .kind = .this });
    var writes: std.AutoHashMapUnmanaged(u32, u32) = .empty;
    defer writes.deinit(allocator);
    for (decoded) |*item| {
        const mnemonic = item.instruction.mnemonic;
        if (item.instruction.operand_count_visible >= 2 and tracer.isMemoryOperand(&item.operands[0]) and
            (mnemonic == c.ZYDIS_MNEMONIC_MOV or mnemonic == c.ZYDIS_MNEMONIC_MOVUPS or
                mnemonic == c.ZYDIS_MNEMONIC_MOVAPS or mnemonic == c.ZYDIS_MNEMONIC_MOVDQU))
        {
            try markStoreCoverage(item, &item.operands[0], &regs, allocator, &writes);
        }
        try tracer.stepInstructionState(allocator, item, &regs, &stack);
    }
    const required = [_]struct { name: []const u8, offset: u32 }{
        .{ .name = "vk_physical_device_", .offset = 0x8 },
        .{ .name = "vk_device_", .offset = 0x10 },
        .{ .name = "vk_queue_family_", .offset = 0x18 },
        .{ .name = "vk_queue_", .offset = 0x20 },
        .{ .name = "queue_mutex_", .offset = 0x28 },
    };
    var result: [5]OffsetMatch = undefined;
    for (required, 0..) |field, i| {
        const instruction_rva = writes.get(field.offset) orelse return null;
        result[i] = makeOffsetMatch(field.name, field.offset, "vkdevice_init_store_layout", function_rva, instruction_rva, 1);
    }
    return result;
}

// ---------------------------------------------------------------------------
// VKBackend device offset (scored field-access analysis)
// ---------------------------------------------------------------------------

fn scoreCandidate(scored: *std.AutoHashMapUnmanaged(u32, u32), evidence: *std.AutoHashMapUnmanaged(u32, u32), allocator: std.mem.Allocator, displacement: u32, points: u32, instruction_rva: u32) AnalysisError!void {
    const entry = try scored.getOrPut(allocator, displacement);
    if (!entry.found_existing) entry.value_ptr.* = 0;
    entry.value_ptr.* += points;
    if (!evidence.contains(displacement)) try evidence.put(allocator, displacement, instruction_rva);
}

fn traceBackendCallSite(
    image: *const pe_mod.PeImage,
    allocator: std.mem.Allocator,
    site: tracer.CallSite,
    vk_device_offsets: *const std.AutoHashMapUnmanaged(u32, void),
    scored: *std.AutoHashMapUnmanaged(u32, u32),
    evidence: *std.AutoHashMapUnmanaged(u32, u32),
) AnalysisError!void {
    const scan_end = std.math.add(u32, site.call_rva, 640) catch site.function_end_rva;
    const end = @min(site.function_end_rva, scan_end);
    const max_bytes: usize = if (end > site.function_begin_rva) end - site.function_begin_rva else 4096;
    const decoded = zydis.decodeRange(image, allocator, site.function_begin_rva, end, max_bytes, false) catch |err| switch (err) {
        error.OutOfMemory => return error.OutOfMemory,
        else => return,
    };
    defer allocator.free(decoded);
    var regs: tracer.RegisterMap = .empty;
    defer regs.deinit(allocator);
    var stack: tracer.StackMap = .empty;
    defer stack.deinit(allocator);
    var after_get = false;
    for (decoded) |*item| {
        if (item.rva < site.call_rva) {
            try tracer.stepInstructionState(allocator, item, &regs, &stack);
            continue;
        }
        if (item.rva == site.call_rva) {
            try tracer.setReg(allocator, &regs, c.ZYDIS_REGISTER_RAX, .{ .kind = .backend });
            after_get = true;
            continue;
        }
        if (!after_get) continue;
        if (item.instruction.mnemonic == c.ZYDIS_MNEMONIC_CALL or item.instruction.mnemonic == c.ZYDIS_MNEMONIC_JMP) {
            const this_arg = tracer.getReg(&regs, c.ZYDIS_REGISTER_RCX);
            if (this_arg.kind == .backend_device_candidate) {
                try scoreCandidate(scored, evidence, allocator, this_arg.displacement, 2, item.rva);
            }
        }
        var index: u8 = 0;
        while (index < item.instruction.operand_count_visible) : (index += 1) {
            const operand = &item.operands[index];
            var backend_disp: u32 = 0;
            if (!memoryBaseHasKind(operand, &regs, .backend_device_candidate, &backend_disp)) continue;
            const field_disp = tracer.memoryDisplacementOrZero(operand) orelse continue;
            if (vk_device_offsets.contains(field_disp)) {
                try scoreCandidate(scored, evidence, allocator, backend_disp, 1, item.rva);
            }
        }
        try tracer.stepInstructionState(allocator, item, &regs, &stack);
    }
}

fn bestUniqueScore(scored: *const std.AutoHashMapUnmanaged(u32, u32)) ?u32 {
    if (scored.count() == 0) return null;
    var best_offset: u32 = 0;
    var best_score: u32 = 0;
    var iter = scored.iterator();
    while (iter.next()) |entry| {
        if (entry.value_ptr.* > best_score or best_score == 0) {
            best_score = entry.value_ptr.*;
            best_offset = entry.key_ptr.*;
        }
    }
    if (best_score == 0) return null;
    iter = scored.iterator();
    while (iter.next()) |entry| {
        if (entry.key_ptr.* != best_offset and entry.value_ptr.* == best_score) return null;
    }
    return best_offset;
}

fn resolveVKBackendDeviceOffset(
    image: *const pe_mod.PeImage,
    allocator: std.mem.Allocator,
    gpu_backend_get_rva: u32,
    vk_device_offsets: *const std.AutoHashMapUnmanaged(u32, void),
) AnalysisError!?OffsetMatch {
    const sites = tracer.findRel32CallSites(image, allocator, gpu_backend_get_rva) catch |err| switch (err) {
        error.OutOfMemory => return error.OutOfMemory,
        else => return null,
    };
    defer allocator.free(sites);
    var scored: std.AutoHashMapUnmanaged(u32, u32) = .empty;
    defer scored.deinit(allocator);
    var evidence: std.AutoHashMapUnmanaged(u32, u32) = .empty;
    defer evidence.deinit(allocator);
    for (sites) |site| {
        try traceBackendCallSite(image, allocator, site, vk_device_offsets, &scored, &evidence);
    }
    const best_offset = bestUniqueScore(&scored) orelse return null;
    return makeOffsetMatch("device", best_offset, "gpu_backend_get_device_field_access", gpu_backend_get_rva, evidence.get(best_offset) orelse 0, 1);
}

// ---------------------------------------------------------------------------
// Offset orchestration
// ---------------------------------------------------------------------------

pub fn resolveBinaryOffsets(
    image: *const pe_mod.PeImage,
    allocator: std.mem.Allocator,
    symbol_results: []const symbols.TargetResult,
    forensic_results: []const symbols.TargetResult,
    offset_results: []OffsetResult,
) AnalysisError!void {
    const getter = requiredRva(image, forensic_results, "GPU_texture_format");
    for (symbol_results) |*result| {
        if (!std.mem.eql(u8, result.id, "VKTexture_init_swapchain") or result.matches.items.len != 1 or getter == null) continue;
        const match = result.matches.items[0];
        const kind = formatArgument(match.name) orelse continue;
        try resolveVKTextureOffsets(image, allocator, match.rva, getter.?, kind, findOffsetResult(offset_results, "vk_texture.device_format").?, findOffsetResult(offset_results, "vk_texture.image").?);
    }

    var vk_device_offset_values: std.AutoHashMapUnmanaged(u32, void) = .empty;
    defer vk_device_offset_values.deinit(allocator);
    const vkdevice_init = blk: {
        for (forensic_results) |*r| {
            if (std.mem.eql(u8, r.id, "VKDevice_init")) break :blk uniqueExecutableRva(image, r);
        }
        break :blk null;
    };
    if (vkdevice_init) |init_rva| {
        if (try resolveVKDeviceOffsets(image, allocator, init_rva)) |device_offsets| {
            const mapping = [_]struct { id: []const u8, member: []const u8 }{
                .{ .id = "vk_device.physical_device", .member = "vk_physical_device_" },
                .{ .id = "vk_device.device", .member = "vk_device_" },
                .{ .id = "vk_device.queue_family", .member = "vk_queue_family_" },
                .{ .id = "vk_device.queue", .member = "vk_queue_" },
                .{ .id = "vk_device.queue_mutex", .member = "queue_mutex_" },
            };
            for (device_offsets) |match| {
                for (mapping) |item| {
                    if (std.mem.eql(u8, match.member_name, item.member)) {
                        if (findOffsetResult(offset_results, item.id)) |r| try setBinaryOffset(r, allocator, match);
                        try vk_device_offset_values.put(allocator, match.offset, {});
                    }
                }
            }
        }
    }

    if (requiredRva(image, symbol_results, "GPU_backend_get")) |backend_get| {
        if (vk_device_offset_values.count() > 0) {
            if (try resolveVKBackendDeviceOffset(image, allocator, backend_get, &vk_device_offset_values)) |backend_device| {
                if (findOffsetResult(offset_results, "vk_backend.device")) |r| try setBinaryOffset(r, allocator, backend_device);
            }
        }
    }
}
