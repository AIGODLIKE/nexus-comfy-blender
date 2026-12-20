// Binary analysis: field-offset inference and constant inference over the
// PE image, driven by symbol/forensic anchor RVAs. Faithful translation of
// the C++ index_resolver/binary_resolver strategies; no new heuristics.

const std = @import("std");
const pe_mod = @import("pe.zig");
const symbols = @import("symbols.zig");
const tracer = @import("tracer.zig");
const zydis = @import("zydis.zig");

const c = zydis.c;

pub const AnalysisError = error{OutOfMemory};

pub const OffsetMatch = struct {
    offset: u32,
    type_name: []const u8 = "binary_evidence",
    member_name: []const u8,
    strategy: []const u8,
    function_rva: u32,
    instruction_rva: u32,
    candidate_count: usize,
    base_offset: u32 = 0,
    base_function_rva: u32 = 0,
    store_bits: u16 = 0,
    parameter_index: u8 = 0,
};

pub const OffsetResult = struct {
    id: []const u8,
    matches: std.ArrayList(OffsetMatch) = .empty,

    pub fn init(id: []const u8) OffsetResult {
        return .{ .id = id };
    }
    pub fn deinit(self: *OffsetResult, allocator: std.mem.Allocator) void {
        self.matches.deinit(allocator);
    }
};

pub const ConstantMatch = struct {
    value: i64,
    enum_name: []const u8,
    name: []const u8,
    strategy: []const u8,
    function_name: []const u8,
    function_rva: u32,
    instruction_rva: u32,
    call_rva: u32,
    candidate_count: usize,
    has_string_rva: bool = false,
    string_rva: u32 = 0,
    table_rva: u32 = 0,
    table_entries: u32 = 0,
};

pub const ConstantDiagnostic = struct {
    source_function: []const u8 = "",
    source_param_index: u32 = 0,
    expected_enum: []const u8 = "",
    resolved_type_chain: []const []const u8 = &.{},
    member: []const u8 = "",
    status: []const u8 = "not_evaluated",
    message: []const u8 = "",
};

pub const ConstantResult = struct {
    id: []const u8,
    matches: std.ArrayList(ConstantMatch) = .empty,
    diagnostic: ConstantDiagnostic = .{},

    pub fn init(id: []const u8) ConstantResult {
        return .{ .id = id };
    }
    pub fn deinit(self: *ConstantResult, allocator: std.mem.Allocator) void {
        self.matches.deinit(allocator);
    }
};

pub fn makeOffsetMatch(member: []const u8, offset: u32, strategy: []const u8, function_rva: u32, instruction_rva: u32, candidate_count: usize) OffsetMatch {
    return .{
        .offset = offset,
        .member_name = member,
        .strategy = strategy,
        .function_rva = function_rva,
        .instruction_rva = instruction_rva,
        .candidate_count = candidate_count,
    };
}

pub fn setBinaryOffset(result: *OffsetResult, allocator: std.mem.Allocator, match: OffsetMatch) AnalysisError!void {
    result.matches.clearRetainingCapacity();
    try result.matches.append(allocator, match);
}

pub const BinaryConstantEvidence = struct {
    value: i64,
    strategy: []const u8,
    function_name: []const u8,
    function_rva: u32,
    instruction_rva: u32,
    call_rva: u32,
    candidate_count: usize,
    string_rva: u32 = 0,
    table_rva: u32 = 0,
    table_entries: u32 = 0,
};

pub fn setBinaryConstant(
    result: *ConstantResult,
    allocator: std.mem.Allocator,
    evidence: BinaryConstantEvidence,
) AnalysisError!void {
    result.matches.clearRetainingCapacity();
    var match: ConstantMatch = .{
        .value = evidence.value,
        .enum_name = if (std.mem.eql(u8, evidence.strategy, "pinned_stable_enum")) "pinned_stable_enum" else "binary_evidence",
        .name = result.id,
        .strategy = evidence.strategy,
        .function_name = evidence.function_name,
        .function_rva = evidence.function_rva,
        .instruction_rva = evidence.instruction_rva,
        .call_rva = evidence.call_rva,
        .candidate_count = evidence.candidate_count,
        .table_rva = evidence.table_rva,
        .table_entries = evidence.table_entries,
    };
    if (evidence.string_rva != 0) {
        match.string_rva = evidence.string_rva;
        match.has_string_rva = true;
    }
    try result.matches.append(allocator, match);
    result.diagnostic.status = "ok";
    result.diagnostic.message = if (std.mem.eql(u8, evidence.strategy, "pinned_stable_enum")) "validated pinned stable enum" else "resolved from binary evidence";
}

pub fn uniqueExecutableRva(image: *const pe_mod.PeImage, result: ?*const symbols.TargetResult) ?u32 {
    const r = result orelse return null;
    var unique: ?u32 = null;
    for (r.matches.items) |m| {
        if (!image.isExecutableRva(m.rva)) continue;
        if (unique != null and unique.? != m.rva) return null;
        unique = m.rva;
    }
    return unique;
}

pub fn requiredRva(image: *const pe_mod.PeImage, results: []const symbols.TargetResult, id: []const u8) ?u32 {
    for (results) |*r| {
        if (std.mem.eql(u8, r.id, id)) return uniqueExecutableRva(image, r);
    }
    return null;
}

pub fn findOffsetResult(results: []OffsetResult, id: []const u8) ?*OffsetResult {
    for (results) |*r| {
        if (std.mem.eql(u8, r.id, id)) return r;
    }
    return null;
}

pub fn findConstantResult(results: []ConstantResult, id: []const u8) ?*ConstantResult {
    for (results) |*r| {
        if (std.mem.eql(u8, r.id, id)) return r;
    }
    return null;
}

test "offset results use the caller allocator for their full lifetime" {
    var result = OffsetResult.init("field");
    defer result.deinit(std.testing.allocator);
    try setBinaryOffset(&result, std.testing.allocator, makeOffsetMatch("member", 8, "test", 0x1000, 0x1004, 1));
    try std.testing.expectEqual(@as(usize, 1), result.matches.items.len);
    try std.testing.expectEqual(@as(u32, 8), result.matches.items[0].offset);
}
