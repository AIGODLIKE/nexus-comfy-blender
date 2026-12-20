// PE/COFF image access: headers, sections, RVA mapping, RSDS debug record,
// .pdata function ranges, and bounded binary scanners. All untrusted
// arithmetic is checked; every structural problem is a structured error.

const std = @import("std");
const limits = @import("limits.zig");

pub const PeError = error{
    FileNotFound,
    FileTooLarge,
    Truncated,
    BadDosSignature,
    BadPeSignature,
    UnsupportedOptionalHeaderMagic,
    UnsupportedMachine,
    TooManySections,
    BadDataDirectory,
    BadSectionTable,
    SectionCacheTooLarge,
    ImageCacheTooLarge,
    RvaOutOfRange,
    MissingDebugDirectory,
    MissingRsds,
    BadRsds,
    Overflow,
    OutOfMemory,
};

pub const RsdsInfo = struct {
    guid: [16]u8,
    age: u32,
    pdb_path_buf: [1024]u8,
    pdb_path_len: u32,

    pub fn pdbPath(self: *const RsdsInfo) []const u8 {
        return self.pdb_path_buf[0..self.pdb_path_len];
    }

    /// Format as an uppercase braced GUID string, e.g. {XXXXXXXX-XXXX-...}.
    pub fn formatGuid(self: *const RsdsInfo, buf: *[38]u8) []u8 {
        const g = self.guid;
        const hex = "0123456789ABCDEF";
        var i: usize = 0;
        buf[i] = '{';
        i += 1;
        // GUID text form follows the first-three-fields little-endian layout.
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

pub const Section = struct {
    name: [8]u8,
    virtual_address: u32,
    virtual_size: u32,
    raw_offset: u32,
    raw_size: u32,
    characteristics: u32,

    pub fn isExecutable(self: Section) bool {
        return self.characteristics & 0x20000000 != 0; // IMAGE_SCN_MEM_EXECUTE
    }
    pub fn isReadable(self: Section) bool {
        return self.characteristics & 0x40000000 != 0; // IMAGE_SCN_MEM_READ
    }
    pub fn nameSlice(self: Section) []const u8 {
        const len = std.mem.indexOfScalar(u8, &self.name, 0) orelse 8;
        return self.name[0..len];
    }
};

pub const FunctionRange = struct { start: u32, end: u32 };

const CachedPeLayout = struct {
    image_base: u64,
    data_directory_offset: usize,
    data_directory_count: u32,
    section_table_offset: usize,
    section_count: u16,
};

fn parseCachedPeLayout(data: []const u8) PeError!CachedPeLayout {
    if (data.len < 0x40) return PeError.Truncated;
    if (data[0] != 'M' or data[1] != 'Z') return PeError.BadDosSignature;
    const pe_off = readU32(data, 0x3C) catch return PeError.Truncated;
    if (@as(u64, pe_off) + 24 > data.len) return PeError.Truncated;
    if (!std.mem.eql(u8, data[pe_off..][0..4], "PE\x00\x00")) return PeError.BadPeSignature;
    if ((readU16(data, pe_off + 4) catch return PeError.Truncated) != 0x8664) return PeError.UnsupportedMachine;
    const section_count = readU16(data, pe_off + 6) catch return PeError.Truncated;
    if (section_count == 0 or section_count > limits.max_pe_sections) return PeError.TooManySections;
    const optional_size = readU16(data, pe_off + 20) catch return PeError.Truncated;
    const optional_offset = pe_off + 24;
    if (@as(u64, optional_offset) + optional_size > data.len) return PeError.Truncated;
    if ((readU16(data, optional_offset) catch return PeError.Truncated) != 0x20B or optional_size < 112) {
        return PeError.UnsupportedOptionalHeaderMagic;
    }
    const directory_count = readU32(data, optional_offset + 108) catch return PeError.Truncated;
    if (directory_count > 16 or @as(u64, 112) + @as(u64, directory_count) * 8 > optional_size) {
        return PeError.BadDataDirectory;
    }
    const section_table = optional_offset + optional_size;
    if (@as(u64, section_table) + @as(u64, section_count) * 40 > data.len) return PeError.BadSectionTable;
    return .{
        .image_base = readU64(data, optional_offset + 24) catch return PeError.Truncated,
        .data_directory_offset = optional_offset + 112,
        .data_directory_count = directory_count,
        .section_table_offset = section_table,
        .section_count = section_count,
    };
}

fn parseCachedSections(
    allocator: std.mem.Allocator,
    data: []const u8,
    layout: CachedPeLayout,
) PeError![]Section {
    const sections = allocator.alloc(Section, layout.section_count) catch return PeError.OutOfMemory;
    errdefer allocator.free(sections);
    for (sections, 0..) |*section, index| {
        const off = layout.section_table_offset + 40 * index;
        var name: [8]u8 = undefined;
        @memcpy(&name, data[off..][0..8]);
        section.* = .{
            .name = name,
            .virtual_size = readU32(data, off + 8) catch return PeError.Truncated,
            .virtual_address = readU32(data, off + 12) catch return PeError.Truncated,
            .raw_size = readU32(data, off + 16) catch return PeError.Truncated,
            .raw_offset = readU32(data, off + 20) catch return PeError.Truncated,
            .characteristics = readU32(data, off + 36) catch return PeError.Truncated,
        };
        const raw_end = @as(u64, section.raw_offset) + section.raw_size;
        const virtual_end = @as(u64, section.virtual_address) + @max(section.virtual_size, section.raw_size);
        if (raw_end > data.len or virtual_end > @as(u64, std.math.maxInt(u32)) + 1) return PeError.BadSectionTable;
        for (sections[0..index]) |previous| {
            const previous_span = @max(previous.virtual_size, previous.raw_size);
            const current_span = @max(section.virtual_size, section.raw_size);
            if (previous_span != 0 and current_span != 0 and
                @as(u64, previous.virtual_address) < virtual_end and
                @as(u64, section.virtual_address) < @as(u64, previous.virtual_address) + previous_span)
            {
                return PeError.BadSectionTable;
            }
        }
    }
    return sections;
}

pub const PeImage = struct {
    allocator: std.mem.Allocator,
    data: []u8, // entire image cached; bounded by limits.max_cached_image_bytes
    sections: []Section,
    pdata_ranges: []FunctionRange,
    image_base: u64,

    pub fn open(allocator: std.mem.Allocator, io: std.Io, path: []const u8) PeError!PeImage {
        var file = std.Io.Dir.openFile(.cwd(), io, path, .{}) catch |err| switch (err) {
            error.FileNotFound => return PeError.FileNotFound,
            else => return PeError.Truncated,
        };
        defer file.close(io);
        const stat = file.stat(io) catch return PeError.Truncated;
        const size = stat.size;
        if (size > limits.max_cached_image_bytes) return PeError.ImageCacheTooLarge;
        if (size > limits.max_file_size) return PeError.FileTooLarge;
        const data = allocator.alloc(u8, @intCast(size)) catch return PeError.OutOfMemory;
        errdefer allocator.free(data);
        const got = file.readPositionalAll(io, data, 0) catch return PeError.Truncated;
        if (got != data.len) return PeError.Truncated;
        return parse(allocator, data);
    }

    pub fn close(self: *PeImage, allocator: std.mem.Allocator) void {
        allocator.free(self.pdata_ranges);
        allocator.free(self.sections);
        allocator.free(self.data);
    }

    fn parse(allocator: std.mem.Allocator, data: []u8) PeError!PeImage {
        const layout = try parseCachedPeLayout(data);
        const sections = try parseCachedSections(allocator, data, layout);
        errdefer allocator.free(sections);
        var image: PeImage = .{
            .allocator = allocator,
            .data = data,
            .sections = sections,
            .pdata_ranges = &.{},
            .image_base = layout.image_base,
        };
        try image.loadPdata(allocator, layout);
        return image;
    }

    fn loadPdata(image: *PeImage, allocator: std.mem.Allocator, layout: CachedPeLayout) PeError!void {
        // .pdata function ranges from the EXCEPTION directory (index 3).
        if (layout.data_directory_count >= 4) {
            const ex_rva = readU32(image.data, layout.data_directory_offset + 3 * 8) catch return PeError.Truncated;
            const ex_size = readU32(image.data, layout.data_directory_offset + 3 * 8 + 4) catch return PeError.Truncated;
            if (ex_rva != 0 and ex_size != 0) {
                if (ex_size % 12 != 0) return PeError.BadDataDirectory;
                const count = ex_size / 12;
                if (count > limits.max_pdata_entries) return PeError.BadDataDirectory;
                if (count > 0) {
                    const ranges = allocator.alloc(FunctionRange, count) catch return PeError.OutOfMemory;
                    errdefer allocator.free(ranges);
                    var n: usize = 0;
                    for (0..count) |i| {
                        const rva = std.math.add(u32, ex_rva, @as(u32, @intCast(i * 12))) catch return PeError.Overflow;
                        const entry = image.readRvaBytes(rva, 12) catch return PeError.BadDataDirectory;
                        const begin = readU32(entry, 0) catch return PeError.BadDataDirectory;
                        const end = readU32(entry, 4) catch return PeError.BadDataDirectory;
                        if (end > begin) {
                            ranges[n] = .{ .start = begin, .end = end };
                            n += 1;
                        }
                    }
                    std.mem.sort(FunctionRange, ranges[0..n], {}, struct {
                        fn lt(_: void, a: FunctionRange, b: FunctionRange) bool {
                            return a.start < b.start;
                        }
                    }.lt);
                    if (n == 0) {
                        allocator.free(ranges);
                    } else {
                        image.pdata_ranges = allocator.realloc(ranges, n) catch return PeError.OutOfMemory;
                    }
                }
            }
        }
    }

    pub fn sectionForRva(self: *const PeImage, rva: u32) ?*const Section {
        for (self.sections) |*sec| {
            const span = @max(sec.virtual_size, sec.raw_size);
            if (rva >= sec.virtual_address and rva - sec.virtual_address < span) return sec;
        }
        return null;
    }

    pub fn isExecutableRva(self: *const PeImage, rva: u32) bool {
        const sec = self.sectionForRva(rva) orelse return false;
        return sec.isExecutable();
    }

    pub fn isRdataRva(self: *const PeImage, rva: u32) bool {
        const sec = self.sectionForRva(rva) orelse return false;
        const nm = sec.nameSlice();
        if (std.mem.eql(u8, nm, ".rdata") or std.mem.eql(u8, nm, ".data")) return true;
        return sec.isReadable() and !sec.isExecutable();
    }

    pub fn rvaToOffset(self: *const PeImage, rva: u32, len: u32) PeError!usize {
        const sec = self.sectionForRva(rva) orelse return PeError.RvaOutOfRange;
        const span = @max(sec.virtual_size, sec.raw_size);
        const in_sec = rva - sec.virtual_address;
        if (len > span or in_sec > span - len) return PeError.RvaOutOfRange;
        if (len > sec.raw_size or in_sec > sec.raw_size - len) return PeError.RvaOutOfRange;
        const off = @as(u64, sec.raw_offset) + in_sec;
        if (off + len > self.data.len) return PeError.RvaOutOfRange;
        return @intCast(off);
    }

    pub fn readRvaBytes(self: *const PeImage, rva: u32, len: u32) PeError![]const u8 {
        const off = try self.rvaToOffset(rva, len);
        return self.data[off .. off + len];
    }

    pub fn readRvaI32(self: *const PeImage, rva: u32) PeError!i32 {
        const bytes = try self.readRvaBytes(rva, 4);
        return std.mem.readInt(i32, bytes[0..4], .little);
    }

    pub fn readRvaU64(self: *const PeImage, rva: u32) PeError!u64 {
        const bytes = try self.readRvaBytes(rva, 8);
        return std.mem.readInt(u64, bytes[0..8], .little);
    }

    pub fn vaToRva(self: *const PeImage, va: u64) u32 {
        if (va < self.image_base) return 0;
        const rva = va - self.image_base;
        if (rva > std.math.maxInt(u32)) return 0;
        return @intCast(rva);
    }

    pub fn exactFunctionRange(self: *const PeImage, rva: u32) ?FunctionRange {
        for (self.pdata_ranges) |range| {
            if (range.start == rva) return range;
            if (range.start > rva) break;
        }
        return null;
    }

    pub fn asciiEquals(self: *const PeImage, rva: u32, text: []const u8) bool {
        if (!self.isRdataRva(rva) or text.len > 127) return false;
        const bytes = self.readRvaBytes(rva, @intCast(text.len + 1)) catch return false;
        return bytes[text.len] == 0 and std.mem.eql(u8, bytes[0..text.len], text);
    }

    /// Binary-search the .pdata range table; falls back to [rva, rva+512).
    pub fn functionRangeForRva(self: *const PeImage, rva: u32) FunctionRange {
        var lo: usize = 0;
        var hi: usize = self.pdata_ranges.len;
        while (lo < hi) {
            const mid = (lo + hi) / 2;
            const range = self.pdata_ranges[mid];
            if (rva < range.start) {
                hi = mid;
            } else if (rva >= range.end) {
                lo = mid + 1;
            } else {
                return range;
            }
        }
        // Nearest preceding range may still contain it after unsorted inputs.
        if (lo > 0) {
            const range = self.pdata_ranges[lo - 1];
            if (rva >= range.start and rva < range.end) return range;
        }
        return .{ .start = rva, .end = std.math.add(u32, rva, 512) catch rva };
    }
};

fn readU16(data: []const u8, off: usize) PeError!u16 {
    if (off > data.len or 2 > data.len - off) return PeError.Truncated;
    return std.mem.readInt(u16, data[off..][0..2], .little);
}

fn readU32(data: []const u8, off: usize) PeError!u32 {
    if (off > data.len or 4 > data.len - off) return PeError.Truncated;
    return std.mem.readInt(u32, data[off..][0..4], .little);
}

fn readU64(data: []const u8, off: usize) PeError!u64 {
    if (off > data.len or 8 > data.len - off) return PeError.Truncated;
    return std.mem.readInt(u64, data[off..][0..8], .little);
}

const PeHeaders = struct {
    debug_rva: u32,
    debug_size: u32,
    entry_count: u32,
    sections: []Section,
    sections_buf: *[limits.max_pe_sections]Section,
};

fn readPeHeaders(header: *const [4096]u8, sections_buf: *[limits.max_pe_sections]Section) PeError!PeHeaders {
    if (header[0] != 'M' or header[1] != 'Z') return PeError.BadDosSignature;
    const pe_off = readU32(header, 0x3C) catch return PeError.Truncated;
    if (@as(u64, pe_off) + 24 > header.len) return PeError.Truncated;
    if (!std.mem.eql(u8, header[pe_off..][0..4], "PE\x00\x00")) return PeError.BadPeSignature;
    if ((readU16(header, pe_off + 4) catch return PeError.Truncated) != 0x8664) return PeError.UnsupportedMachine;
    const num_sections = readU16(header, pe_off + 6) catch return PeError.Truncated;
    if (num_sections == 0 or num_sections > limits.max_pe_sections) return PeError.TooManySections;
    const opt_size = readU16(header, pe_off + 20) catch return PeError.Truncated;
    const opt_off = pe_off + 24;
    if (@as(u64, opt_off) + opt_size > header.len) return PeError.Truncated;
    const magic = readU16(header, opt_off) catch return PeError.Truncated;
    if (magic != 0x20B or opt_size < 112) return PeError.UnsupportedOptionalHeaderMagic;
    const dd_off = opt_off + 112;
    const num_dirs = readU32(header, opt_off + 108) catch return PeError.Truncated;
    if (num_dirs > 16 or @as(u64, 112) + @as(u64, num_dirs) * 8 > opt_size) return PeError.BadDataDirectory;
    if (num_dirs < 7) return PeError.MissingDebugDirectory;
    const debug_rva = readU32(header, dd_off + 6 * 8) catch return PeError.Truncated;
    const debug_size = readU32(header, dd_off + 6 * 8 + 4) catch return PeError.Truncated;
    if (debug_rva == 0 or debug_size == 0) return PeError.MissingDebugDirectory;
    if (debug_size % 28 != 0) return PeError.BadDataDirectory;
    const entry_count = debug_size / 28;
    if (entry_count > 256) return PeError.BadDataDirectory;

    const sec_off = opt_off + opt_size;
    if (@as(u64, sec_off) + @as(u64, num_sections) * 40 > header.len) return PeError.BadSectionTable;
    const sections = sections_buf[0..num_sections];
    for (sections, 0..) |*sec, i| {
        const off = sec_off + 40 * i;
        var name: [8]u8 = undefined;
        @memcpy(&name, header[off..][0..8]);
        sec.* = .{
            .name = name,
            .virtual_size = readU32(header, off + 8) catch return PeError.Truncated,
            .virtual_address = readU32(header, off + 12) catch return PeError.Truncated,
            .raw_size = readU32(header, off + 16) catch return PeError.Truncated,
            .raw_offset = readU32(header, off + 20) catch return PeError.Truncated,
            .characteristics = readU32(header, off + 36) catch return PeError.Truncated,
        };
    }
    return .{
        .debug_rva = debug_rva,
        .debug_size = debug_size,
        .entry_count = entry_count,
        .sections = sections,
        .sections_buf = sections_buf,
    };
}

fn mapSectionsRva(secs: []const Section, file_size: u64, rva: u32, len: u32) PeError!usize {
    for (secs) |*sec| {
        const span = @max(sec.virtual_size, sec.raw_size);
        if (rva >= sec.virtual_address and rva - sec.virtual_address < span) {
            const in_sec = rva - sec.virtual_address;
            if (len > sec.raw_size or in_sec > sec.raw_size - len) return PeError.RvaOutOfRange;
            const off = @as(u64, sec.raw_offset) + in_sec;
            if (off + len > file_size) return PeError.RvaOutOfRange;
            return @intCast(off);
        }
    }
    return PeError.RvaOutOfRange;
}

fn parseRsdsRecord(record: *const [4096]u8, data_size: u32) PeError!RsdsInfo {
    if (!std.mem.eql(u8, record[0..4], "RSDS")) return PeError.MissingRsds;
    var guid: [16]u8 = undefined;
    @memcpy(&guid, record[4..20]);
    const age = std.mem.readInt(u32, record[20..24], .little);
    const path_region = record[24..data_size];
    const path_len = std.mem.indexOfScalar(u8, path_region, 0) orelse return PeError.BadRsds;
    const path_bytes = path_region[0..path_len];
    if (path_bytes.len == 0 or path_bytes.len > 1024) return PeError.BadRsds;
    var info: RsdsInfo = .{
        .guid = guid,
        .age = age,
        .pdb_path_buf = undefined,
        .pdb_path_len = @intCast(path_bytes.len),
    };
    @memcpy(info.pdb_path_buf[0..path_bytes.len], path_bytes);
    return info;
}

test "RSDS paths must be NUL terminated inside the declared record" {
    var record = [_]u8{0} ** 4096;
    @memcpy(record[0..4], "RSDS");
    @memset(record[24..31], 'x');
    try std.testing.expectError(PeError.BadRsds, parseRsdsRecord(&record, 31));

    record[30] = 0;
    const info = try parseRsdsRecord(&record, 31);
    try std.testing.expectEqualStrings("xxxxxx", info.pdbPath());
}

/// Lightweight RSDS reader that never caches whole sections.
pub fn readRsdsInfo(allocator: std.mem.Allocator, io: std.Io, path: []const u8) PeError!RsdsInfo {
    _ = allocator;
    var file = std.Io.Dir.openFile(.cwd(), io, path, .{}) catch |err| switch (err) {
        error.FileNotFound => return PeError.FileNotFound,
        else => return PeError.Truncated,
    };
    defer file.close(io);
    const stat = file.stat(io) catch return PeError.Truncated;
    const size = stat.size;
    if (size > limits.max_file_size) return PeError.FileTooLarge;
    var header: [4096]u8 = undefined;
    if (size < header.len) return PeError.Truncated;
    const got = file.readPositionalAll(io, &header, 0) catch return PeError.Truncated;
    if (got != header.len) return PeError.Truncated;
    var sections_buf: [limits.max_pe_sections]Section = undefined;
    const headers = try readPeHeaders(&header, &sections_buf);

    var entry: [28]u8 = undefined;
    for (0..headers.entry_count) |i| {
        const entry_rva = std.math.add(u32, headers.debug_rva, @as(u32, @intCast(i * 28))) catch return PeError.Overflow;
        const entry_off = mapSectionsRva(headers.sections, size, entry_rva, 28) catch return PeError.MissingRsds;
        const got_entry = file.readPositionalAll(io, &entry, entry_off) catch return PeError.Truncated;
        if (got_entry != entry.len) return PeError.Truncated;
        const dbg_type = std.mem.readInt(u32, entry[12..16], .little);
        const data_size = std.mem.readInt(u32, entry[16..20], .little);
        const data_rva = std.mem.readInt(u32, entry[20..24], .little);
        if (dbg_type != 2) continue; // IMAGE_DEBUG_TYPE_CODEVIEW
        if (data_size < 24 or data_size > 4096) return PeError.BadRsds;
        const data_off = mapSectionsRva(headers.sections, size, data_rva, data_size) catch return PeError.BadRsds;
        var record: [4096]u8 = undefined;
        const got_rec = file.readPositionalAll(io, record[0..data_size], data_off) catch return PeError.Truncated;
        if (got_rec != data_size) return PeError.Truncated;
        if (!std.mem.eql(u8, record[0..4], "RSDS")) continue;
        return parseRsdsRecord(&record, data_size);
    }
    return PeError.MissingRsds;
}
