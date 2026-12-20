// Narrow Zydis decoder wrapper: x86-64 linear decoding with
// instruction/operand metadata via the mirrored ABI (zydis_abi.zig).

const std = @import("std");
const pe_mod = @import("pe.zig");
const limits = @import("limits.zig");
const abi = @import("zydis_abi.zig");

pub const c = abi;

pub const DisasmError = error{
    DecodeFailed,
    InvalidRange,
    OutOfMemory,
};

pub const DecodedInstruction = struct {
    rva: u32,
    instruction: abi.ZydisDecodedInstruction,
    operands: [abi.ZYDIS_MAX_OPERAND_COUNT]abi.ZydisDecodedOperand,
};

pub fn relativeTarget(item: *const DecodedInstruction) ?u32 {
    if (item.instruction.operand_count_visible == 0 or item.operands[0].type != c.ZYDIS_OPERAND_TYPE_IMMEDIATE) return null;
    const target = @as(i64, item.rva) + item.instruction.length + item.operands[0].payload.imm.value.s;
    if (target < 0 or target > std.math.maxInt(u32)) return null;
    return @intCast(target);
}

/// Decode code only up to its first return or proven external tail jump.
/// Leaf wrappers without unwind metadata must terminate in a short prefix.
pub fn decodePrefix(image: *const pe_mod.PeImage, allocator: std.mem.Allocator, rva: u32) DisasmError![]DecodedInstruction {
    const exact = image.exactFunctionRange(rva);
    const end = if (exact) |range| range.end else std.math.add(u32, rva, 32) catch return error.InvalidRange;
    if (end <= rva or end - rva > limits.max_decode_bytes_per_function) return error.InvalidRange;
    var decoder: c.ZydisDecoder = undefined;
    if ((c.ZydisDecoderInit(&decoder, c.ZYDIS_MACHINE_MODE_LONG_64, c.ZYDIS_STACK_WIDTH_64) & 0x80000000) != 0) return error.DecodeFailed;
    var out: std.ArrayList(DecodedInstruction) = .empty;
    errdefer out.deinit(allocator);
    var cursor = rva;
    while (cursor < end) {
        const section = image.sectionForRva(cursor) orelse return error.InvalidRange;
        if (!section.isExecutable()) return error.InvalidRange;
        const available = @min(end - cursor, section.raw_size -| (cursor - section.virtual_address));
        const bytes = image.readRvaBytes(cursor, @min(available, 15)) catch return error.InvalidRange;
        var item: DecodedInstruction = .{ .rva = cursor, .instruction = undefined, .operands = undefined };
        if ((c.ZydisDecoderDecodeFull(&decoder, bytes.ptr, bytes.len, &item.instruction, &item.operands) & 0x80000000) != 0 or item.instruction.length == 0) return error.DecodeFailed;
        const mnemonic = item.instruction.mnemonic;
        if (exact == null and (mnemonic == c.ZYDIS_MNEMONIC_CALL or item.instruction.meta.category == c.ZYDIS_CATEGORY_COND_BR)) return error.InvalidRange;
        try out.append(allocator, item);
        cursor += item.instruction.length;
        if (mnemonic == c.ZYDIS_MNEMONIC_RET) return out.toOwnedSlice(allocator);
        if (mnemonic == c.ZYDIS_MNEMONIC_JMP) {
            if (relativeTarget(&item)) |target| {
                if (exact == null or target < rva or target >= end) return out.toOwnedSlice(allocator);
            } else if (exact == null) return error.InvalidRange;
        }
    }
    return error.InvalidRange;
}

/// Linearly decode [begin_rva, end_rva) capped at max_bytes, optionally
/// stopping after the first RET. Bounded by limits.max_decode_bytes_per_function.
pub fn decodeRange(
    image: *const pe_mod.PeImage,
    allocator: std.mem.Allocator,
    begin_rva: u32,
    end_rva: u32,
    max_bytes: usize,
    stop_at_ret: bool,
) DisasmError![]DecodedInstruction {
    if (begin_rva >= end_rva) return DisasmError.InvalidRange;
    const capped = @min(max_bytes, limits.max_decode_bytes_per_function);
    const wanted = @min(capped, @as(usize, end_rva - begin_rva));
    const bytes = image.readRvaBytes(begin_rva, @intCast(wanted)) catch return DisasmError.InvalidRange;
    var decoder: abi.ZydisDecoder = undefined;
    if ((abi.ZydisDecoderInit(&decoder, abi.ZYDIS_MACHINE_MODE_LONG_64, abi.ZYDIS_STACK_WIDTH_64) & 0x80000000) != 0) {
        return DisasmError.DecodeFailed;
    }
    var out: std.ArrayList(DecodedInstruction) = .empty;
    errdefer out.deinit(allocator);
    var offset: usize = 0;
    while (offset < bytes.len) {
        var item: DecodedInstruction = .{
            .rva = begin_rva + @as(u32, @intCast(offset)),
            .instruction = undefined,
            .operands = undefined,
        };
        const status = abi.ZydisDecoderDecodeFull(
            &decoder,
            bytes.ptr + offset,
            bytes.len - offset,
            &item.instruction,
            &item.operands,
        );
        if ((status & 0x80000000) != 0) break;
        if (item.instruction.length == 0) break;
        try out.append(allocator, item);
        offset += item.instruction.length;
        if (stop_at_ret and item.instruction.mnemonic == abi.ZYDIS_MNEMONIC_RET) break;
    }
    if (out.items.len == 0) return DisasmError.DecodeFailed;
    return out.toOwnedSlice(allocator) catch return DisasmError.OutOfMemory;
}

pub fn decodeFunction(
    image: *const pe_mod.PeImage,
    allocator: std.mem.Allocator,
    function_rva: u32,
    max_bytes: usize,
    stop_at_ret: bool,
) DisasmError![]DecodedInstruction {
    const range = image.functionRangeForRva(function_rva);
    return decodeRange(image, allocator, range.start, range.end, max_bytes, stop_at_ret);
}
