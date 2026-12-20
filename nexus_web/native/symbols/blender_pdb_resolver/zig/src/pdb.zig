// PDB layer on top of the MSF container: PDB Info stream identity, DBI
// header and sub-stream indexes, module info list, shared symbol record
// stream, and module symbol streams. Layout support is bounded to what the
// official samples actually use (see .cache/zig-migration/pdb_features.json).

const std = @import("std");
const limits = @import("limits.zig");
const msf_mod = @import("msf.zig");

pub const PdbError = error{
    Truncated,
    BadPdbInfoStream,
    UnsupportedPdbInfoVersion,
    BadDbiStream,
    UnsupportedDbiVersion,
    BadModuleInfo,
    UnsupportedFeature,
    Overflow,
    OutOfMemory,
} || msf_mod.MsfError;

pub const pdb_info_stream_index: u32 = 1;
pub const dbi_stream_index: u32 = 3;
pub const pdb_info_version_supported: u32 = 20000404;
pub const dbi_version_supported: u32 = 19990903;

pub const PdbInfo = struct {
    version: u32,
    signature: u32, // informational only; never used for EXE/PDB matching
    age: u32,
    guid: [16]u8,

    pub fn formatGuid(self: *const PdbInfo, buf: *[38]u8) []u8 {
        const g = self.guid;
        const hex = "0123456789ABCDEF";
        var i: usize = 0;
        buf[i] = '{';
        i += 1;
        const order = [16]u8{ 3, 2, 1, 0, 5, 4, 7, 6, 8, 9, 10, 11, 12, 13, 14, 15 };
        for (order, 0..) |b, n| {
            buf[i] = hex[g[b] >> 4];
            buf[i + 1] = hex[g[b] & 0xF];
            i += 2;
            if (n == 3 or n == 5 or n == 7 or n == 9) {
                buf[i] = '-';
                i += 1;
            }
        }
        buf[i] = '}';
        return buf[0 .. i + 1];
    }
};

pub const DbiFlags = struct {
    pub const was_incrementally_linked: u16 = 1;
    pub const are_private_symbols_stripped: u16 = 2;
};

pub const DbiHeader = struct {
    version: u32,
    age: u32,
    global_stream: u16,
    public_stream: u16,
    sym_record_stream: u16,
    flags: u16,
    machine: u16,
    mod_info_size: i32,
    section_contrib_size: i32,
    section_map_size: i32,
    source_info_size: i32,
    type_server_map_size: i32,
    optional_dbg_header_size: i32,
    ec_substream_size: i32,
};

pub const ModuleInfo = struct {
    sym_stream: u16,
    sym_byte_size: u32,
    name: []const u8,
};

const DebugStreams = struct {
    section_header_stream: i16,
    has_omap: bool,
};

fn parsePdbInfo(bytes: []const u8) PdbError!PdbInfo {
    if (bytes.len < 28) return PdbError.BadPdbInfoStream;
    const info: PdbInfo = .{
        .version = std.mem.readInt(u32, bytes[0..4], .little),
        .signature = std.mem.readInt(u32, bytes[4..8], .little),
        .age = std.mem.readInt(u32, bytes[8..12], .little),
        .guid = bytes[12..28].*,
    };
    if (info.version != pdb_info_version_supported) return PdbError.UnsupportedPdbInfoVersion;
    return info;
}

fn parseDbiHeader(bytes: []const u8) PdbError!DbiHeader {
    if (bytes.len < 64) return PdbError.BadDbiStream;
    if (std.mem.readInt(i32, bytes[0..4], .little) != -1) return PdbError.BadDbiStream;
    const dbi: DbiHeader = .{
        .version = std.mem.readInt(u32, bytes[4..8], .little),
        .age = std.mem.readInt(u32, bytes[8..12], .little),
        .global_stream = std.mem.readInt(u16, bytes[12..14], .little),
        .public_stream = std.mem.readInt(u16, bytes[16..18], .little),
        .sym_record_stream = std.mem.readInt(u16, bytes[20..22], .little),
        .mod_info_size = std.mem.readInt(i32, bytes[24..28], .little),
        .section_contrib_size = std.mem.readInt(i32, bytes[28..32], .little),
        .section_map_size = std.mem.readInt(i32, bytes[32..36], .little),
        .source_info_size = std.mem.readInt(i32, bytes[36..40], .little),
        .type_server_map_size = std.mem.readInt(i32, bytes[40..44], .little),
        .optional_dbg_header_size = std.mem.readInt(i32, bytes[48..52], .little),
        .ec_substream_size = std.mem.readInt(i32, bytes[52..56], .little),
        .flags = std.mem.readInt(u16, bytes[56..58], .little),
        .machine = std.mem.readInt(u16, bytes[58..60], .little),
    };
    if (dbi.version != dbi_version_supported) return PdbError.UnsupportedDbiVersion;
    if (dbi.machine != 0x8664) return PdbError.UnsupportedFeature;
    if (dbi.mod_info_size < 0 or dbi.section_contrib_size < 0 or
        dbi.section_map_size < 0 or dbi.source_info_size < 0 or
        dbi.type_server_map_size < 0 or dbi.optional_dbg_header_size < 0 or
        dbi.ec_substream_size < 0) return PdbError.BadDbiStream;
    return dbi;
}

fn parseDebugStreams(dbi: DbiHeader, bytes: []const u8) PdbError!DebugStreams {
    var optdbg_off: u64 = 64;
    inline for (.{ "mod_info_size", "section_contrib_size", "section_map_size", "source_info_size", "type_server_map_size", "ec_substream_size" }) |field| {
        optdbg_off = std.math.add(u64, optdbg_off, @as(u32, @intCast(@field(dbi, field)))) catch return PdbError.Overflow;
    }
    const optional_size: u32 = @intCast(dbi.optional_dbg_header_size);
    const end = std.math.add(u64, optdbg_off, optional_size) catch return PdbError.Overflow;
    if (end > bytes.len) return PdbError.BadDbiStream;
    var result: DebugStreams = .{ .section_header_stream = -1, .has_omap = false };
    if (optional_size >= 10) {
        const omap_to = std.mem.readInt(i16, bytes[optdbg_off + 6 ..][0..2], .little);
        const omap_from = std.mem.readInt(i16, bytes[optdbg_off + 8 ..][0..2], .little);
        result.has_omap = (omap_to >= 0) or (omap_from >= 0);
    }
    if (optional_size >= 12) {
        result.section_header_stream = std.mem.readInt(i16, bytes[optdbg_off + 10 ..][0..2], .little);
    }
    return result;
}

fn parseModules(allocator: std.mem.Allocator, dbi: DbiHeader, bytes: []const u8) PdbError![]ModuleInfo {
    const mod_info_end = std.math.add(u64, 64, @as(u32, @intCast(dbi.mod_info_size))) catch return PdbError.Overflow;
    if (mod_info_end > bytes.len) return PdbError.BadDbiStream;
    var modules: std.ArrayList(ModuleInfo) = .empty;
    errdefer {
        for (modules.items) |module| allocator.free(module.name);
        modules.deinit(allocator);
    }
    var off: u64 = 64;
    while (off < mod_info_end) {
        if (off + 64 > mod_info_end or modules.items.len >= limits.max_modules) return PdbError.BadModuleInfo;
        const name_start: usize = @intCast(off + 64);
        const region = bytes[name_start..@intCast(mod_info_end)];
        const name_len = std.mem.indexOfScalar(u8, region, 0) orelse return PdbError.BadModuleInfo;
        if (name_len > limits.max_symbol_name_bytes) return PdbError.BadModuleInfo;
        const after_name = name_start + name_len + 1;
        const obj_region = bytes[after_name..@intCast(mod_info_end)];
        const obj_len = std.mem.indexOfScalar(u8, obj_region, 0) orelse return PdbError.BadModuleInfo;
        if (obj_len > limits.max_symbol_name_bytes) return PdbError.BadModuleInfo;
        const rec_end = after_name + obj_len + 1;
        const rec_size = (rec_end - @as(usize, @intCast(off)) + 3) & ~@as(usize, 3);
        const owned_name = allocator.dupe(u8, region[0..name_len]) catch return PdbError.OutOfMemory;
        errdefer allocator.free(owned_name);
        modules.append(allocator, .{
            .sym_stream = std.mem.readInt(u16, bytes[off + 34 ..][0..2], .little),
            .sym_byte_size = std.mem.readInt(u32, bytes[off + 36 ..][0..4], .little),
            .name = owned_name,
        }) catch return PdbError.OutOfMemory;
        off += rec_size;
    }
    if (off != mod_info_end) return PdbError.BadModuleInfo;
    return modules.toOwnedSlice(allocator) catch return PdbError.OutOfMemory;
}

pub const Pdb = struct {
    msf: msf_mod.MsfFile,
    info: PdbInfo,
    dbi: DbiHeader,
    modules: []ModuleInfo,
    /// Index of the section-header stream (optional dbg index 5); -1 when
    /// absent. Used for segment:offset -> RVA math without a PE image.
    section_header_stream: i16,
    /// OMAP streams change pre/post instrumentation address mapping. Until
    /// OMAP translation is implemented and verified, their presence is a
    /// hard refusal (never fall back to plain section math).
    has_omap: bool,

    pub fn open(allocator: std.mem.Allocator, io: std.Io, path: []const u8) PdbError!Pdb {
        var msf = try msf_mod.MsfFile.open(allocator, io, path);
        errdefer msf.close(allocator);

        // --- PDB Info stream (identity) ---
        const info_bytes = msf.readWholeStream(allocator, pdb_info_stream_index) catch |err| switch (err) {
            error.OutOfMemory => return PdbError.OutOfMemory,
            else => return PdbError.BadPdbInfoStream,
        };
        defer allocator.free(info_bytes);
        const info = try parsePdbInfo(info_bytes);

        // --- DBI stream (header + module info substream) ---
        const dbi_bytes = msf.readWholeStream(allocator, dbi_stream_index) catch |err| switch (err) {
            error.OutOfMemory => return PdbError.OutOfMemory,
            else => return PdbError.BadDbiStream,
        };
        defer allocator.free(dbi_bytes);
        const dbi = try parseDbiHeader(dbi_bytes);
        const debug_streams = try parseDebugStreams(dbi, dbi_bytes);
        const modules = try parseModules(allocator, dbi, dbi_bytes);
        errdefer {
            for (modules) |module| allocator.free(module.name);
            allocator.free(modules);
        }

        return .{
            .msf = msf,
            .info = info,
            .dbi = dbi,
            .modules = modules,
            .section_header_stream = debug_streams.section_header_stream,
            .has_omap = debug_streams.has_omap,
        };
    }

    /// Parse the section-header stream copy (40-byte IMAGE_SECTION_HEADER
    /// entries). Required for RVA translation when no PE image is present.
    pub fn readSectionHeaders(self: *const Pdb, allocator: std.mem.Allocator) PdbError![]@import("pe.zig").Section {
        const pe_mod = @import("pe.zig");
        if (self.section_header_stream < 0) return PdbError.UnsupportedFeature;
        const index: u32 = @intCast(self.section_header_stream);
        const bytes = self.msf.readWholeStream(allocator, index) catch |err| switch (err) {
            error.OutOfMemory => return PdbError.OutOfMemory,
            else => return PdbError.BadDbiStream,
        };
        errdefer allocator.free(bytes);
        if (bytes.len % 40 != 0) return PdbError.BadDbiStream;
        const count = bytes.len / 40;
        if (count == 0 or count > limits.max_pe_sections) return PdbError.BadDbiStream;
        const sections = allocator.alloc(pe_mod.Section, count) catch return PdbError.OutOfMemory;
        for (sections, 0..) |*sec, i| {
            const off = i * 40;
            var name: [8]u8 = undefined;
            @memcpy(&name, bytes[off..][0..8]);
            sec.* = .{
                .name = name,
                .virtual_size = std.mem.readInt(u32, bytes[off + 8 ..][0..4], .little),
                .virtual_address = std.mem.readInt(u32, bytes[off + 12 ..][0..4], .little),
                .raw_size = std.mem.readInt(u32, bytes[off + 16 ..][0..4], .little),
                .raw_offset = std.mem.readInt(u32, bytes[off + 20 ..][0..4], .little),
                .characteristics = std.mem.readInt(u32, bytes[off + 36 ..][0..4], .little),
            };
        }
        allocator.free(bytes);
        return sections;
    }

    pub fn close(self: *Pdb, allocator: std.mem.Allocator) void {
        for (self.modules) |m| allocator.free(m.name);
        allocator.free(self.modules);
        self.msf.close(allocator);
    }
};
