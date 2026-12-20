// Symbol matching engine: the four-tier scan (public exact -> function
// exact -> public relaxed -> function relaxed), per-tier uniqueness, RVA
// dedup, segment:offset -> RVA translation, and executable-section checks.

const std = @import("std");
const limits = @import("limits.zig");
const pe_mod = @import("pe.zig");
const codeview = @import("codeview.zig");
const targets = @import("targets.zig");

pub const SymbolsError = error{
    Overflow,
    OutOfMemory,
} || codeview.CodeViewError;

pub const SymbolTag = enum {
    public,
    function,

    pub fn text(self: SymbolTag) []const u8 {
        return switch (self) {
            .public => "public",
            .function => "function",
        };
    }
};

pub const Match = struct {
    rva: u32,
    tag: SymbolTag,
    name: []const u8,
};

pub const TargetResult = struct {
    id: []const u8,
    matches: std.ArrayList(Match),

    pub fn init(id: []const u8) TargetResult {
        return .{ .id = id, .matches = .empty };
    }

    pub fn deinit(self: *TargetResult, allocator: std.mem.Allocator) void {
        self.matches.deinit(allocator);
    }

    pub fn addIfNew(self: *TargetResult, allocator: std.mem.Allocator, rva: u32, tag: SymbolTag, name: []const u8) SymbolsError!void {
        if (rva == 0) return;
        for (self.matches.items) |m| {
            if (m.rva == rva) return;
        }
        try self.matches.append(allocator, .{ .rva = rva, .tag = tag, .name = name });
    }

    pub fn hasMatch(self: *const TargetResult) bool {
        return self.matches.items.len > 0;
    }
};

/// Translate a 1-based segment:offset pair to a PE RVA using the provided
/// section table (PE sections, or the PDB section-header stream copy).
/// Unmappable records yield 0, which callers drop (parity with the DIA
/// baseline discarding rva == 0).
pub fn segmentOffsetToRva(sections: []const pe_mod.Section, segment: u16, offset: u32) u32 {
    if (segment == 0 or segment > sections.len) return 0;
    const sec = sections[segment - 1];
    const span = @max(sec.virtual_size, sec.raw_size);
    if (span == 0 or offset >= span) return 0;
    const rva = std.math.add(u64, sec.virtual_address, offset) catch return 0;
    if (rva > std.math.maxInt(u32)) return 0;
    return @intCast(rva);
}

/// One bounded scan pass over pre-collected records. A record feeds at most
/// the first matching target (public list, then forensic, then internal),
/// mirroring the baseline's break-on-first-hit semantics.
const RecordScan = struct {
    sections: []const pe_mod.Section,
    tier_exact: bool,
    missing_only: bool,
    sets: ScanSets,
    allocator: std.mem.Allocator,
};

fn scanRecords(
    comptime kind: targets.SymbolKind,
    records: []const codeview.SymbolRecord,
    scan: RecordScan,
) SymbolsError!void {
    if (scan.missing_only) {
        var any_missing = false;
        for (scan.sets.public_results) |*r| {
            if (!r.hasMatch()) {
                any_missing = true;
                break;
            }
        }
        if (!any_missing) {
            for (scan.sets.forensic_results) |*r| {
                if (!r.hasMatch()) {
                    any_missing = true;
                    break;
                }
            }
        }
        if (!any_missing) return;
    }

    for (records) |rec| {
        const rva = segmentOffsetToRva(scan.sections, rec.segment, rec.offset);
        if (rva == 0) continue;
        const tag: SymbolTag = switch (kind) {
            .public_symbol => .public,
            .function_symbol => .function,
        };
        const match_input: MatchInput = .{
            .rva = rva,
            .tag = tag,
            .record_name = rec.name,
            .tier_exact = scan.tier_exact,
            .missing_only = scan.missing_only,
            .allocator = scan.allocator,
        };
        const consumed = try matchAgainstResults(scan.sets.public_results, targets.symbol_targets, match_input);
        if (consumed) continue;
        const forensic_consumed = try matchAgainstResults(scan.sets.forensic_results, targets.forensic_targets, match_input);
        if (forensic_consumed) continue;
    }
}

const MatchInput = struct {
    rva: u32,
    tag: SymbolTag,
    record_name: []const u8,
    tier_exact: bool,
    missing_only: bool,
    allocator: std.mem.Allocator,
};

fn matchAgainstResults(
    results: []TargetResult,
    descs: anytype,
    input: MatchInput,
) SymbolsError!bool {
    for (results, 0..) |*result, i| {
        if (input.missing_only and result.hasMatch()) continue;
        const desc = descs[i];
        if (comptime @hasField(@TypeOf(desc), "is_data")) {
            if (desc.is_data) {
                const exact = std.mem.eql(u8, input.record_name, "?pygpu_textureformat_items@@3QBUPyC_StringEnumItems@@B") or std.mem.eql(u8, input.record_name, "?pygpu_textureformat_items@blender@@3QBUPyC_StringEnumItems@1@B");
                if (exact) {
                    try result.addIfNew(input.allocator, input.rva, input.tag, input.record_name);
                    return true;
                }
                continue;
            }
        }
        const hit = if (input.tier_exact)
            targets.decoratedNameMatches(result.id, desc.extra_decorated_tokens, input.record_name)
        else
            targets.relaxedNameMatches(desc.queries, input.record_name);
        if (hit) {
            try result.addIfNew(input.allocator, input.rva, input.tag, input.record_name);
            return true;
        }
    }
    return false;
}

pub const ScanSets = struct {
    public_results: []TargetResult,
    forensic_results: []TargetResult,
};

/// Full four-tier scan. `public_records` comes from the shared symbol
/// record stream; `function_records` is the concatenation of all module
/// procedure records. Tiers 2-4 fill missing targets only.
pub fn scanTargetSet(
    sets: ScanSets,
    public_records: []const codeview.SymbolRecord,
    function_records: []const codeview.SymbolRecord,
    sections: []const pe_mod.Section,
    allocator: std.mem.Allocator,
) SymbolsError!void {
    try scanRecords(.public_symbol, public_records, .{ .sections = sections, .tier_exact = true, .missing_only = false, .sets = sets, .allocator = allocator });
    try scanRecords(.function_symbol, function_records, .{ .sections = sections, .tier_exact = true, .missing_only = true, .sets = sets, .allocator = allocator });
    try scanRecords(.public_symbol, public_records, .{ .sections = sections, .tier_exact = false, .missing_only = true, .sets = sets, .allocator = allocator });
    try scanRecords(.function_symbol, function_records, .{ .sections = sections, .tier_exact = false, .missing_only = true, .sets = sets, .allocator = allocator });
}

/// Keep only matches whose RVA lands in an executable section (only when a
/// PE image is available; the PDB-only diagnostic path keeps all matches,
/// mirroring the baseline behavior).
pub fn filterExecutableMatches(image: ?*const pe_mod.PeImage, results: []TargetResult, allocator: std.mem.Allocator) SymbolsError!void {
    const img = image orelse return;
    for (results) |*result| {
        var kept: std.ArrayList(Match) = .empty;
        errdefer kept.deinit(allocator);
        for (result.matches.items) |m| {
            if (img.isExecutableRva(m.rva)) {
                try kept.append(allocator, m);
            }
        }
        result.matches.deinit(allocator);
        result.matches = kept;
    }
}

/// Internal data anchors must never be accepted as executable functions.
pub fn filterForensicMatches(image: ?*const pe_mod.PeImage, results: []TargetResult, allocator: std.mem.Allocator) SymbolsError!void {
    const img = image orelse return;
    for (results, targets.forensic_targets) |*result, target| {
        var kept: std.ArrayList(Match) = .empty;
        errdefer kept.deinit(allocator);
        for (result.matches.items) |m| {
            const valid = if (target.is_data) img.isRdataRva(m.rva) and !img.isExecutableRva(m.rva) else img.isExecutableRva(m.rva);
            if (valid) try kept.append(allocator, m);
        }
        result.matches.deinit(allocator);
        result.matches = kept;
    }
}

test "segment offsets cannot escape their declared section" {
    const sections = [_]pe_mod.Section{.{
        .name = ".text\x00\x00\x00".*,
        .virtual_address = 0x1000,
        .virtual_size = 0x100,
        .raw_offset = 0x400,
        .raw_size = 0x200,
        .characteristics = 0x60000020,
    }};
    try std.testing.expectEqual(@as(u32, 0x11FF), segmentOffsetToRva(&sections, 1, 0x1FF));
    try std.testing.expectEqual(@as(u32, 0), segmentOffsetToRva(&sections, 1, 0x200));
    try std.testing.expectEqual(@as(u32, 0), segmentOffsetToRva(&sections, 0, 0));
}
