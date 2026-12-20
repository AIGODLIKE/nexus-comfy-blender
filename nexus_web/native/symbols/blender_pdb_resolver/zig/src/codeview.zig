// CodeView symbol record traversal: bounded iteration over the shared
// symbol record stream (S_PUB32 sources) and per-module symbol areas
// (S_LPROC32 sources). Unknown non-critical records are skipped by length;
// only framing corruption or structurally invalid target records fail.

const std = @import("std");
const limits = @import("limits.zig");
const pdb_mod = @import("pdb.zig");

pub const CodeViewError = error{
    Truncated,
    BadRecordFraming,
    RecordTooLarge,
    NameTooLong,
    BadModuleSymbolStream,
    Overflow,
    OutOfMemory,
} || pdb_mod.PdbError;

pub const record_kind_pub32: u16 = 0x110E;
pub const record_kind_lproc32: u16 = 0x110F;
pub const record_kind_gproc32: u16 = 0x1110;
pub const record_kind_end: u16 = 0x0006;
// ID / DPC procedure variants seen in the wild; supported per spec when a
// sample requires them (current official samples carry S_LPROC32 only).
pub const record_kind_lproc32_id: u16 = 0x1146;
pub const record_kind_gproc32_id: u16 = 0x1147;
pub const record_kind_lproc32_dpc: u16 = 0x1155;
pub const record_kind_lproc32_dpc_id: u16 = 0x1156;

pub const cv_signature_c13: u32 = 4;

pub const SymbolRecord = struct {
    segment: u16,
    offset: u32,
    name: []const u8,
};

fn isProcedureKind(kind: u16) bool {
    return switch (kind) {
        record_kind_lproc32,
        record_kind_gproc32,
        record_kind_lproc32_id,
        record_kind_gproc32_id,
        record_kind_lproc32_dpc,
        record_kind_lproc32_dpc_id,
        => true,
        else => false,
    };
}

/// Iterate S_PUB32 records of the shared symbol record stream.
/// `bytes` must be the whole stream (bounded by limits.max_stream_bytes).
pub fn pubSymbolRecords(
    bytes: []const u8,
    allocator: std.mem.Allocator,
) CodeViewError![]SymbolRecord {
    var out: std.ArrayList(SymbolRecord) = .empty;
    errdefer out.deinit(allocator);
    var off: usize = 0;
    var count: u32 = 0;
    while (off + 4 <= bytes.len) {
        if (count >= limits.max_symbol_records_per_stream) return CodeViewError.Overflow;
        count += 1;
        const length = std.mem.readInt(u16, bytes[off..][0..2], .little);
        if (length < 2 or off + 2 + length > bytes.len) return CodeViewError.BadRecordFraming;
        const rec_end = off + 2 + length;
        const kind = std.mem.readInt(u16, bytes[off + 2 ..][0..2], .little);
        if (kind == record_kind_pub32) {
            const payload = bytes[off + 4 .. rec_end];
            // S_PUB32: flags u32, offset u32, segment u16, name (NUL).
            if (payload.len < 10) return CodeViewError.BadRecordFraming;
            const name_bytes = payload[10..];
            const name_len = std.mem.indexOfScalar(u8, name_bytes, 0) orelse return CodeViewError.BadRecordFraming;
            if (name_len > limits.max_symbol_name_bytes) return CodeViewError.NameTooLong;
            try out.append(allocator, .{
                .offset = std.mem.readInt(u32, payload[4..8], .little),
                .segment = std.mem.readInt(u16, payload[8..10], .little),
                .name = name_bytes[0..name_len],
            });
        }
        off = rec_end;
    }
    if (off != bytes.len) return CodeViewError.BadRecordFraming;
    return out.toOwnedSlice(allocator) catch return CodeViewError.OutOfMemory;
}

/// Iterate procedure records (S_LPROC32 and variants) of one module stream's
/// symbol area. The symbol area starts with a 4-byte C13 signature; a
/// trailing run of zero bytes is a benign terminator, not corruption.
pub fn procedureRecords(
    bytes: []const u8,
    allocator: std.mem.Allocator,
) CodeViewError![]SymbolRecord {
    var out: std.ArrayList(SymbolRecord) = .empty;
    errdefer out.deinit(allocator);
    if (bytes.len < 4) {
        if (bytes.len == 0) return out.toOwnedSlice(allocator) catch return CodeViewError.OutOfMemory;
        return CodeViewError.BadModuleSymbolStream;
    }
    const signature = std.mem.readInt(u32, bytes[0..4], .little);
    if (signature != cv_signature_c13) return CodeViewError.BadModuleSymbolStream;
    var off: usize = 4;
    var count: u32 = 0;
    while (off + 4 <= bytes.len) {
        if (count >= limits.max_symbol_records_per_stream) return CodeViewError.Overflow;
        count += 1;
        const length = std.mem.readInt(u16, bytes[off..][0..2], .little);
        if (length < 2 or off + 2 + length > bytes.len) {
            // Official samples carry a fixed 4-byte trailer after the last
            // symbol record in every module stream (observed values are
            // small multiples of four, not a record header). A remainder
            // too small for any valid record is a benign terminator, not
            // corruption; larger broken spans are framing errors.
            if (bytes.len - off <= 4) break;
            return CodeViewError.BadRecordFraming;
        }
        const rec_end = off + 2 + length;
        const kind = std.mem.readInt(u16, bytes[off + 2 ..][0..2], .little);
        if (isProcedureKind(kind)) {
            const payload = bytes[off + 4 .. rec_end];
            // CV_PROCSYM fixed part is 35 bytes; name starts at offset 35.
            if (payload.len < 35) return CodeViewError.BadRecordFraming;
            const name_bytes = payload[35..];
            const name_len = std.mem.indexOfScalar(u8, name_bytes, 0) orelse return CodeViewError.BadRecordFraming;
            if (name_len > limits.max_symbol_name_bytes) return CodeViewError.NameTooLong;
            try out.append(allocator, .{
                .offset = std.mem.readInt(u32, payload[28..32], .little),
                .segment = std.mem.readInt(u16, payload[32..34], .little),
                .name = name_bytes[0..name_len],
            });
        }
        off = rec_end;
    }
    return out.toOwnedSlice(allocator) catch return CodeViewError.OutOfMemory;
}

test "public symbols reject malformed framing" {
    const allocator = std.testing.allocator;
    const malformed = [_]u8{ 3, 0, 0x0e, 0x11 };
    try std.testing.expectError(CodeViewError.BadRecordFraming, pubSymbolRecords(&malformed, allocator));
}

test "unknown records count toward the stream limit" {
    const allocator = std.testing.allocator;
    const record_count = @as(usize, limits.max_symbol_records_per_stream) + 1;
    const bytes = try allocator.alloc(u8, record_count * 4);
    defer allocator.free(bytes);
    for (0..record_count) |index| {
        const off = index * 4;
        std.mem.writeInt(u16, bytes[off..][0..2], 2, .little);
        std.mem.writeInt(u16, bytes[off + 2 ..][0..2], 0, .little);
    }
    try std.testing.expectError(CodeViewError.Overflow, pubSymbolRecords(bytes, allocator));
}
