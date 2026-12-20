// Blender symbol extractor, pure Zig implementation.
// Entry point: strict CLI, single JSON object on stdout, structured exits.

const std = @import("std");
const analysis = @import("analysis.zig");
const cli = @import("cli.zig");
const codeview = @import("codeview.zig");
const constants = @import("constants.zig");
const json = @import("json.zig");
const offsets = @import("offsets.zig");
const pe = @import("pe.zig");
const pdb = @import("pdb.zig");
const symbols = @import("symbols.zig");
const targets = @import("targets.zig");
const public = @import("targets_public.zig");

const exit_ok: u8 = 0;
const exit_bad_args: u8 = 2;
const exit_pe_error: u8 = 3;
const exit_pdb_error: u8 = 4;
const exit_incomplete: u8 = 5;
const exit_internal: u8 = 6;

const RunError = error{
    BadArgs,
    MissingExe,
    MissingRsds,
    MissingPdb,
    PeLoadFailed,
    PdbLoadFailed,
    PdbMismatch,
    OutOfMemory,
    WriteFailed,
};

fn failureJson(io: std.Io, code: []const u8, message: []const u8) u8 {
    var buf: [4096]u8 = undefined;
    var w = std.Io.File.stdout().writer(io, &buf);
    var j = json.Writer(*std.Io.Writer){ .out = &w.interface };
    j.raw("{\"ok\":false,\"error_code\":") catch return exit_internal;
    j.string(code) catch return exit_internal;
    j.raw(",\"message\":") catch return exit_internal;
    j.string(message) catch return exit_internal;
    j.raw("}\n") catch return exit_internal;
    w.interface.flush() catch return exit_internal;
    return exit_ok; // caller substitutes the real exit code
}

fn report(io: std.Io, code: []const u8, message: []const u8, exit_code: u8) u8 {
    const write_status = failureJson(io, code, message);
    return if (write_status == exit_ok) exit_code else write_status;
}

pub fn main(init: std.process.Init) u8 {
    const io = init.io;
    const allocator = init.gpa;
    const code = run(allocator, io) catch |err| switch (err) {
        RunError.OutOfMemory => json.writeStaticFallback(io),
        RunError.BadArgs => report(io, "bad_args", "invalid command-line arguments", exit_bad_args),
        RunError.MissingExe => report(io, "missing_exe", "executable file not found", exit_bad_args),
        RunError.MissingRsds => report(io, "missing_rsds", "executable has no RSDS debug record", exit_pe_error),
        RunError.MissingPdb => report(io, "missing_pdb", "PDB file not found", exit_bad_args),
        RunError.PeLoadFailed => report(io, "pe_load_failed", "failed to load PE image", exit_pe_error),
        RunError.PdbLoadFailed => report(io, "pdb_load_failed", "failed to load or parse PDB", exit_pdb_error),
        RunError.PdbMismatch => report(io, "pdb_mismatch", "PDB Guid/Age does not match the executable RSDS identity", exit_pdb_error),
        RunError.WriteFailed => exit_internal,
    };
    return code;
}

fn run(allocator: std.mem.Allocator, io: std.Io) RunError!u8 {
    const start = std.Io.Timestamp.now(io, .awake);
    const cmd_line = std.os.windows.peb().ProcessParameters.CommandLine.slice();
    var win_args = std.process.Args.Iterator.Windows.init(allocator, cmd_line) catch return RunError.OutOfMemory;
    defer win_args.deinit();
    const opts = cli.parse(&win_args) catch return RunError.BadArgs;

    var stdout_buf: [64 * 1024]u8 = undefined;
    var stdout_writer = std.Io.File.stdout().writer(io, &stdout_buf);
    var j = json.Writer(*std.Io.Writer){ .out = &stdout_writer.interface };

    switch (opts.mode) {
        .identity_only => {
            const exe_path = opts.exe.?;
            var rsds = pe.readRsdsInfo(allocator, io, exe_path) catch |err| switch (err) {
                error.FileNotFound => return RunError.MissingExe,
                error.OutOfMemory => return RunError.OutOfMemory,
                error.MissingDebugDirectory, error.MissingRsds => return RunError.MissingRsds,
                else => return RunError.PeLoadFailed,
            };
            try emitIdentity(&j, io, start, exe_path, &rsds);
            try flush(&stdout_writer);
            return exit_ok;
        },
        .validate_pdb, .pdb_diagnostic, .full_extract => {},
    }

    // Resolve the PDB path for the remaining modes.
    var pdb_path_buf: [4096]u8 = undefined;
    const pdb_path = try resolvePdbPath(&opts, &pdb_path_buf);

    // EXE identity for full extraction.
    var rsds: ?pe.RsdsInfo = null;
    if (opts.mode == .full_extract) {
        rsds = pe.readRsdsInfo(allocator, io, opts.exe.?) catch |err| switch (err) {
            error.FileNotFound => return RunError.MissingExe,
            error.OutOfMemory => return RunError.OutOfMemory,
            error.MissingDebugDirectory, error.MissingRsds => return RunError.MissingRsds,
            else => return RunError.PeLoadFailed,
        };
    }

    var pdb_file = pdb.Pdb.open(allocator, io, pdb_path) catch |err| switch (err) {
        error.FileNotFound => return RunError.MissingPdb,
        error.OutOfMemory => return RunError.OutOfMemory,
        else => return RunError.PdbLoadFailed,
    };
    defer pdb_file.close(allocator);
    if (pdb_file.has_omap) return RunError.PdbLoadFailed;

    if (opts.mode == .full_extract) {
        const expected = rsds.?;
        if (!std.mem.eql(u8, &expected.guid, &pdb_file.info.guid) or expected.age != pdb_file.info.age) {
            return RunError.PdbMismatch;
        }
    }

    if (opts.mode == .validate_pdb) {
        try emitPdbValidation(&j, io, start, pdb_path, &pdb_file.info);
        try flush(&stdout_writer);
        return exit_ok;
    }

    // Section table for segment:offset -> RVA translation.
    var image: ?pe.PeImage = null;
    defer if (image) |*img| img.close(allocator);
    var pdb_sections: []pe.Section = &.{};
    defer if (pdb_sections.len > 0) allocator.free(pdb_sections);
    var sections: []const pe.Section = undefined;
    if (opts.mode == .full_extract) {
        image = pe.PeImage.open(allocator, io, opts.exe.?) catch |err| switch (err) {
            error.OutOfMemory => return RunError.OutOfMemory,
            else => return RunError.PeLoadFailed,
        };
        sections = image.?.sections;
    } else {
        pdb_sections = pdb_file.readSectionHeaders(allocator) catch |err| switch (err) {
            error.OutOfMemory => return RunError.OutOfMemory,
            else => return RunError.PdbLoadFailed,
        };
        sections = pdb_sections;
    }
    const image_ptr: ?*const pe.PeImage = if (image) |*img| img else null;

    var records = try collectSymbolRecords(&pdb_file, allocator);
    defer records.deinit(allocator);

    var scan = try prepareAndScanTargets(&records, sections, image_ptr, allocator);
    defer scan.deinit(allocator);

    if (opts.mode == .pdb_diagnostic) {
        try emitPdbDiagnostic(&j, io, start, pdb_path, &pdb_file.info, &scan.public_results);
        try flush(&stdout_writer);
        var missing: usize = 0;
        var ambiguous: usize = 0;
        for (&scan.public_results) |*r| {
            if (r.matches.items.len == 0) missing += 1;
            if (r.matches.items.len > 1) ambiguous += 1;
        }
        return if (missing == 0 and ambiguous == 0) exit_ok else exit_incomplete;
    }

    return runFullAnalysis(&j, io, start, .{
        .opts = &opts,
        .pdb_path = pdb_path,
        .rsds = &rsds.?,
        .info = &pdb_file.info,
        .scan = &scan,
        .image = image_ptr.?,
        .allocator = allocator,
    }, &stdout_writer);
}

const SymbolRecords = struct {
    shared_stream: []u8,
    public_records: []codeview.SymbolRecord,
    function_records: std.ArrayList(codeview.SymbolRecord),
    function_names: std.ArrayList([]u8),

    fn deinit(self: *SymbolRecords, allocator: std.mem.Allocator) void {
        allocator.free(self.shared_stream);
        allocator.free(self.public_records);
        self.function_records.deinit(allocator);
        for (self.function_names.items) |name| allocator.free(name);
        self.function_names.deinit(allocator);
    }
};

fn collectSymbolRecords(pdb_file: *pdb.Pdb, allocator: std.mem.Allocator) RunError!SymbolRecords {
    const shared_stream = pdb_file.msf.readWholeStream(allocator, pdb_file.dbi.sym_record_stream) catch |err| switch (err) {
        error.OutOfMemory => return RunError.OutOfMemory,
        else => return RunError.PdbLoadFailed,
    };
    errdefer allocator.free(shared_stream);
    const public_records = codeview.pubSymbolRecords(shared_stream, allocator) catch |err| switch (err) {
        error.OutOfMemory => return RunError.OutOfMemory,
        else => return RunError.PdbLoadFailed,
    };
    errdefer allocator.free(public_records);

    var function_records: std.ArrayList(codeview.SymbolRecord) = .empty;
    errdefer function_records.deinit(allocator);
    // Scan one module stream at a time. Only matched-record metadata and
    // owned names survive the iteration; large module buffers never pile up.
    var function_names: std.ArrayList([]u8) = .empty;
    errdefer {
        for (function_names.items) |name| allocator.free(name);
        function_names.deinit(allocator);
    }
    for (pdb_file.modules) |module| {
        if (module.sym_stream == 0xFFFF or module.sym_byte_size == 0) continue;
        const stream_index: u32 = module.sym_stream;
        const size = pdb_file.msf.streamSize(stream_index) orelse continue;
        if (size < 4 or module.sym_byte_size > size - 4) return RunError.PdbLoadFailed;
        const area = allocator.alloc(u8, module.sym_byte_size + 4) catch return RunError.OutOfMemory;
        defer allocator.free(area);
        pdb_file.msf.readStream(stream_index, 0, area) catch return RunError.PdbLoadFailed;
        const recs = codeview.procedureRecords(area, allocator) catch |err| switch (err) {
            error.OutOfMemory => return RunError.OutOfMemory,
            else => return RunError.PdbLoadFailed,
        };
        defer allocator.free(recs);
        for (recs) |rec| {
            if (function_records.items.len >= @import("limits.zig").max_symbol_records_per_stream) {
                return RunError.PdbLoadFailed;
            }
            const owned_name = allocator.dupe(u8, rec.name) catch return RunError.OutOfMemory;
            errdefer allocator.free(owned_name);
            try function_names.append(allocator, owned_name);
            errdefer _ = function_names.pop();
            try function_records.append(allocator, .{
                .segment = rec.segment,
                .offset = rec.offset,
                .name = owned_name,
            });
        }
    }
    return .{
        .shared_stream = shared_stream,
        .public_records = public_records,
        .function_records = function_records,
        .function_names = function_names,
    };
}

const ScanResults = struct {
    public_results: [targets.symbol_targets.len]symbols.TargetResult,
    forensic_results: [targets.forensic_targets.len]symbols.TargetResult,

    fn deinit(self: *ScanResults, allocator: std.mem.Allocator) void {
        for (0..self.public_results.len) |i| self.public_results[i].deinit(allocator);
        for (0..self.forensic_results.len) |i| self.forensic_results[i].deinit(allocator);
    }
};

fn prepareAndScanTargets(
    records: *const SymbolRecords,
    sections: []const pe.Section,
    image_ptr: ?*const pe.PeImage,
    allocator: std.mem.Allocator,
) RunError!ScanResults {
    var scan: ScanResults = undefined;
    for (0..scan.public_results.len) |i| {
        scan.public_results[i] = symbols.TargetResult.init(public.symbols[i].name);
    }
    for (targets.forensic_targets, 0..) |t, i| {
        scan.forensic_results[i] = symbols.TargetResult.init(t.id);
    }
    errdefer scan.deinit(allocator);

    symbols.scanTargetSet(.{
        .public_results = &scan.public_results,
        .forensic_results = &scan.forensic_results,
    }, records.public_records, records.function_records.items, sections, allocator) catch |err| switch (err) {
        error.OutOfMemory => return RunError.OutOfMemory,
        else => return RunError.PdbLoadFailed,
    };

    symbols.filterExecutableMatches(image_ptr, &scan.public_results, allocator) catch return RunError.OutOfMemory;
    symbols.filterForensicMatches(image_ptr, &scan.forensic_results, allocator) catch return RunError.OutOfMemory;
    return scan;
}

const FullAnalysisInput = struct {
    opts: *const cli.Options,
    pdb_path: []const u8,
    rsds: *const pe.RsdsInfo,
    info: *const pdb.PdbInfo,
    scan: *ScanResults,
    image: *const pe.PeImage,
    allocator: std.mem.Allocator,
};

fn runFullAnalysis(
    j: anytype,
    io: std.Io,
    start: std.Io.Timestamp,
    input: FullAnalysisInput,
    stdout_writer: anytype,
) RunError!u8 {
    var offset_results: [public.offsets.len]analysis.OffsetResult = undefined;
    for (public.offsets, 0..) |o, i| {
        offset_results[i] = analysis.OffsetResult.init(o.name);
    }
    defer for (0..offset_results.len) |i| offset_results[i].deinit(input.allocator);
    var constant_results: [public.constants.len]analysis.ConstantResult = undefined;
    for (public.constants, 0..) |cn, i| {
        constant_results[i] = analysis.ConstantResult.init(cn.name);
    }
    defer for (0..constant_results.len) |i| constant_results[i].deinit(input.allocator);
    constants.initializeConstantResults(&constant_results);

    offsets.resolveBinaryOffsets(input.image, input.allocator, &input.scan.public_results, &input.scan.forensic_results, &offset_results) catch return RunError.OutOfMemory;
    constants.resolveBinaryConstants(input.image, input.allocator, &input.scan.public_results, &input.scan.forensic_results, &constant_results) catch return RunError.OutOfMemory;

    const exit_code = try emitFull(j, io, start, .{
        .opts = input.opts,
        .pdb_path = input.pdb_path,
        .rsds = input.rsds,
        .info = input.info,
        .public_results = &input.scan.public_results,
        .forensic_results = &input.scan.forensic_results,
        .offset_results = &offset_results,
        .constant_results = &constant_results,
    });
    try flush(stdout_writer);
    return exit_code;
}

fn flush(w: anytype) RunError!void {
    w.interface.flush() catch return RunError.WriteFailed;
}

fn resolvePdbPath(opts: *const cli.Options, buf: []u8) RunError![]const u8 {
    if (opts.pdb_path) |p| return p;
    var dir: []const u8 = undefined;
    if (opts.pdb_dir) |d| {
        dir = d;
    } else if (opts.exe) |exe_path| {
        dir = std.fs.path.dirname(exe_path) orelse ".";
    } else {
        return RunError.BadArgs;
    }
    return std.fmt.bufPrint(buf, "{s}\\blender.pdb", .{dir}) catch return RunError.BadArgs;
}

fn elapsedFields(start: std.Io.Timestamp, io: std.Io) struct { ms: i64, us: i64 } {
    const ns = start.untilNow(io, .awake).nanoseconds;
    const us: i64 = @intCast(@divTrunc(ns + 500, 1000));
    const ms: i64 = @intCast(@divTrunc(us + 500, 1000));
    return .{ .ms = ms, .us = us };
}

fn emitIdentity(j: anytype, io: std.Io, start: std.Io.Timestamp, exe_path: []const u8, rsds: *const pe.RsdsInfo) RunError!void {
    const el = elapsedFields(start, io);
    var guid_buf: [38]u8 = undefined;
    j.raw("{\"ok\":true,") catch return RunError.WriteFailed;
    j.rawFmt("\"elapsed_ms\":{d},\"elapsed_us\":{d},", .{ el.ms, el.us }) catch return RunError.WriteFailed;
    j.stringField("extractor_build", public.extractor_build) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.stringField("exe", exe_path) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.stringField("embedded_pdb_path", rsds.pdbPath()) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.stringField("embedded_pdb_guid", rsds.formatGuid(&guid_buf)) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.uintField("embedded_pdb_age", rsds.age) catch return RunError.WriteFailed;
    j.raw("}\n") catch return RunError.WriteFailed;
}

fn emitPdbValidation(j: anytype, io: std.Io, start: std.Io.Timestamp, pdb_path: []const u8, info: *const pdb.PdbInfo) RunError!void {
    const el = elapsedFields(start, io);
    var guid_buf: [38]u8 = undefined;
    j.raw("{\"ok\":true,") catch return RunError.WriteFailed;
    j.rawFmt("\"elapsed_ms\":{d},\"elapsed_us\":{d},", .{ el.ms, el.us }) catch return RunError.WriteFailed;
    j.stringField("extractor_build", public.extractor_build) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.stringField("pdb", pdb_path) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.stringField("pdb_guid", info.formatGuid(&guid_buf)) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.uintField("pdb_age", info.age) catch return RunError.WriteFailed;
    j.raw("}\n") catch return RunError.WriteFailed;
}

fn emitSymbolEntries(j: anytype, results: []const symbols.TargetResult, executable_checked: bool) RunError!void {
    for (results, 0..) |*result, i| {
        if (i != 0) j.raw(",") catch return RunError.WriteFailed;
        j.string(result.id) catch return RunError.WriteFailed;
        j.raw(":") catch return RunError.WriteFailed;
        if (result.matches.items.len == 1) {
            const m = result.matches.items[0];
            j.raw("{\"rva\":") catch return RunError.WriteFailed;
            j.rawFmt("{d}", .{m.rva}) catch return RunError.WriteFailed;
            j.raw(",\"rva_hex\":") catch return RunError.WriteFailed;
            j.hex32(m.rva) catch return RunError.WriteFailed;
            j.raw(",\"tag\":") catch return RunError.WriteFailed;
            j.string(m.tag.text()) catch return RunError.WriteFailed;
            j.raw(",\"name\":") catch return RunError.WriteFailed;
            j.string(m.name) catch return RunError.WriteFailed;
            j.raw(",\"undecorated\":\"\",\"confidence\":\"high\",\"evidence\":{\"source\":\"pdb\",\"strategy\":\"pdb_symbol_rva\",\"candidate_count\":1,\"tag\":") catch return RunError.WriteFailed;
            j.string(m.tag.text()) catch return RunError.WriteFailed;
            j.raw(",\"name\":") catch return RunError.WriteFailed;
            j.string(m.name) catch return RunError.WriteFailed;
            j.raw(",\"undecorated\":\"\",\"checks\":[\"unique_candidate\"") catch return RunError.WriteFailed;
            if (executable_checked) j.raw(",\"executable_section\"") catch return RunError.WriteFailed;
            j.raw("]}}") catch return RunError.WriteFailed;
        } else {
            const err_name: []const u8 = if (result.matches.items.len == 0) "missing" else "ambiguous";
            j.raw("{\"error\":") catch return RunError.WriteFailed;
            j.string(err_name) catch return RunError.WriteFailed;
            j.rawFmt(",\"count\":{d},\"confidence\":\"low\",\"evidence\":{{\"source\":\"pdb\",\"strategy\":\"pdb_symbol_rva\",\"candidate_count\":{d}}}}}", .{ result.matches.items.len, result.matches.items.len }) catch return RunError.WriteFailed;
        }
    }
}

fn emitPdbDiagnostic(
    j: anytype,
    io: std.Io,
    start: std.Io.Timestamp,
    pdb_path: []const u8,
    info: *const pdb.PdbInfo,
    public_results: []const symbols.TargetResult,
) RunError!void {
    const el = elapsedFields(start, io);
    var missing: usize = 0;
    var ambiguous: usize = 0;
    for (public_results) |*r| {
        if (r.matches.items.len == 0) missing += 1;
        if (r.matches.items.len > 1) ambiguous += 1;
    }
    const ok = missing == 0 and ambiguous == 0;
    var guid_buf: [38]u8 = undefined;
    j.raw("{\"ok\":") catch return RunError.WriteFailed;
    j.raw(if (ok) "true" else "false") catch return RunError.WriteFailed;
    if (!ok) {
        j.raw(",\"error_code\":\"missing_required_symbols\",\"message\":\"required Blender bridge symbols are incomplete\"") catch return RunError.WriteFailed;
    }
    j.rawFmt(",\"elapsed_ms\":{d},\"elapsed_us\":{d},", .{ el.ms, el.us }) catch return RunError.WriteFailed;
    j.stringField("extractor_build", public.extractor_build) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.stringField("pdb", pdb_path) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.stringField("pdb_guid", info.formatGuid(&guid_buf)) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.uintField("pdb_age", info.age) catch return RunError.WriteFailed;
    j.rawFmt(",\"missing_count\":{d},\"ambiguous_count\":{d},", .{ missing, ambiguous }) catch return RunError.WriteFailed;
    j.raw("\"symbols\":{") catch return RunError.WriteFailed;
    try emitSymbolEntries(j, public_results, false);
    j.raw("}}\n") catch return RunError.WriteFailed;
}

fn emitOffsetEntries(j: anytype, results: []const analysis.OffsetResult) RunError!void {
    for (results, 0..) |*result, i| {
        if (i != 0) j.raw(",") catch return RunError.WriteFailed;
        j.string(result.id) catch return RunError.WriteFailed;
        j.raw(":") catch return RunError.WriteFailed;
        if (result.matches.items.len == 1) {
            const m = result.matches.items[0];
            j.raw("{\"offset\":") catch return RunError.WriteFailed;
            j.rawFmt("{d}", .{m.offset}) catch return RunError.WriteFailed;
            j.raw(",\"offset_hex\":") catch return RunError.WriteFailed;
            j.hex32(m.offset) catch return RunError.WriteFailed;
            j.raw(",\"type\":") catch return RunError.WriteFailed;
            j.string(m.type_name) catch return RunError.WriteFailed;
            j.raw(",\"member\":") catch return RunError.WriteFailed;
            j.string(m.member_name) catch return RunError.WriteFailed;
            j.raw(",\"strategy\":") catch return RunError.WriteFailed;
            j.string(m.strategy) catch return RunError.WriteFailed;
            j.rawFmt(",\"function_rva\":{d},\"function_rva_hex\":", .{m.function_rva}) catch return RunError.WriteFailed;
            j.hex32(m.function_rva) catch return RunError.WriteFailed;
            j.rawFmt(",\"instruction_rva\":{d},\"instruction_rva_hex\":", .{m.instruction_rva}) catch return RunError.WriteFailed;
            j.hex32(m.instruction_rva) catch return RunError.WriteFailed;
            const confidence: []const u8 = if (@max(m.candidate_count, 1) == 1) "high" else "low";
            j.rawFmt(",\"candidate_count\":{d},\"confidence\":", .{m.candidate_count}) catch return RunError.WriteFailed;
            j.string(confidence) catch return RunError.WriteFailed;
            j.raw(",\"evidence\":{\"source\":\"binary\",\"strategy\":") catch return RunError.WriteFailed;
            j.string(m.strategy) catch return RunError.WriteFailed;
            j.rawFmt(",\"candidate_count\":{d},\"type\":", .{@max(m.candidate_count, 1)}) catch return RunError.WriteFailed;
            j.string(m.type_name) catch return RunError.WriteFailed;
            j.raw(",\"member\":") catch return RunError.WriteFailed;
            j.string(m.member_name) catch return RunError.WriteFailed;
            j.rawFmt(",\"function_rva\":{d},\"instruction_rva\":{d}", .{ m.function_rva, m.instruction_rva }) catch return RunError.WriteFailed;
            if (m.store_bits != 0) j.rawFmt(",\"base_offset\":{d},\"base_function_rva\":{d},\"store_bits\":{d},\"parameter_index\":{d}", .{ m.base_offset, m.base_function_rva, m.store_bits, m.parameter_index }) catch return RunError.WriteFailed;
            j.raw(",\"checks\":[\"unique_candidate\"]}}") catch return RunError.WriteFailed;
        } else {
            const err_name: []const u8 = if (result.matches.items.len == 0) "missing" else "ambiguous";
            const confidence: []const u8 = if (result.matches.items.len == 1) "high" else "low";
            j.raw("{\"error\":") catch return RunError.WriteFailed;
            j.string(err_name) catch return RunError.WriteFailed;
            j.rawFmt(",\"count\":{d},\"confidence\":", .{result.matches.items.len}) catch return RunError.WriteFailed;
            j.string(confidence) catch return RunError.WriteFailed;
            j.rawFmt(",\"evidence\":{{\"source\":\"binary\",\"strategy\":\"offset_resolution\",\"candidate_count\":{d}}}}}", .{result.matches.items.len}) catch return RunError.WriteFailed;
        }
    }
}

fn emitConstantDiagnostics(j: anytype, results: []const analysis.ConstantResult) RunError!void {
    for (results, 0..) |*result, i| {
        if (i != 0) j.raw(",") catch return RunError.WriteFailed;
        j.string(result.id) catch return RunError.WriteFailed;
        j.raw(":{\"source_function\":") catch return RunError.WriteFailed;
        j.string(result.diagnostic.source_function) catch return RunError.WriteFailed;
        j.rawFmt(",\"source_param_index\":{d},\"expected_enum\":", .{result.diagnostic.source_param_index}) catch return RunError.WriteFailed;
        j.string(result.diagnostic.expected_enum) catch return RunError.WriteFailed;
        j.raw(",\"resolved_type_chain\":[") catch return RunError.WriteFailed;
        for (result.diagnostic.resolved_type_chain, 0..) |chain, k| {
            if (k != 0) j.raw(",") catch return RunError.WriteFailed;
            j.string(chain) catch return RunError.WriteFailed;
        }
        j.raw("],\"member\":") catch return RunError.WriteFailed;
        j.string(result.diagnostic.member) catch return RunError.WriteFailed;
        j.raw(",\"status\":") catch return RunError.WriteFailed;
        j.string(result.diagnostic.status) catch return RunError.WriteFailed;
        j.raw(",\"message\":") catch return RunError.WriteFailed;
        j.string(result.diagnostic.message) catch return RunError.WriteFailed;
        j.raw("}") catch return RunError.WriteFailed;
    }
}

fn emitConstantEntries(j: anytype, results: []const analysis.ConstantResult) RunError!void {
    for (results, 0..) |*result, i| {
        if (i != 0) j.raw(",") catch return RunError.WriteFailed;
        j.string(result.id) catch return RunError.WriteFailed;
        j.raw(":") catch return RunError.WriteFailed;
        const m = result.matches.items[0];
        j.raw("{\"value\":") catch return RunError.WriteFailed;
        j.rawFmt("{d}", .{m.value}) catch return RunError.WriteFailed;
        j.raw(",\"enum\":") catch return RunError.WriteFailed;
        j.string(m.enum_name) catch return RunError.WriteFailed;
        j.raw(",\"name\":") catch return RunError.WriteFailed;
        j.string(m.name) catch return RunError.WriteFailed;
        j.raw(",\"strategy\":") catch return RunError.WriteFailed;
        j.string(m.strategy) catch return RunError.WriteFailed;
        j.raw(",\"function\":") catch return RunError.WriteFailed;
        j.string(m.function_name) catch return RunError.WriteFailed;
        j.rawFmt(",\"function_rva\":{d},\"function_rva_hex\":", .{m.function_rva}) catch return RunError.WriteFailed;
        j.hex32(m.function_rva) catch return RunError.WriteFailed;
        j.rawFmt(",\"instruction_rva\":{d},\"instruction_rva_hex\":", .{m.instruction_rva}) catch return RunError.WriteFailed;
        j.hex32(m.instruction_rva) catch return RunError.WriteFailed;
        j.rawFmt(",\"call_rva\":{d},\"call_rva_hex\":", .{m.call_rva}) catch return RunError.WriteFailed;
        j.hex32(m.call_rva) catch return RunError.WriteFailed;
        const pinned = std.mem.eql(u8, m.enum_name, "pinned_stable_enum");
        const confidence: []const u8 = if (pinned) "medium" else if (@max(m.candidate_count, 1) == 1) "high" else "low";
        j.rawFmt(",\"candidate_count\":{d},\"confidence\":", .{m.candidate_count}) catch return RunError.WriteFailed;
        j.string(confidence) catch return RunError.WriteFailed;
        j.raw(",\"evidence\":{\"source\":") catch return RunError.WriteFailed;
        j.string(if (pinned) "pinned_stable_enum" else "binary") catch return RunError.WriteFailed;
        j.raw(",\"strategy\":") catch return RunError.WriteFailed;
        j.string(m.strategy) catch return RunError.WriteFailed;
        j.rawFmt(",\"candidate_count\":{d},\"function\":", .{@max(m.candidate_count, 1)}) catch return RunError.WriteFailed;
        j.string(m.function_name) catch return RunError.WriteFailed;
        j.rawFmt(",\"function_rva\":{d},\"instruction_rva\":{d},\"call_rva\":{d}", .{ m.function_rva, m.instruction_rva, m.call_rva }) catch return RunError.WriteFailed;
        if (m.has_string_rva) {
            j.rawFmt(",\"string_rva\":{d},\"string_rva_hex\":", .{m.string_rva}) catch return RunError.WriteFailed;
            j.hex32(m.string_rva) catch return RunError.WriteFailed;
        }
        if (m.table_entries != 0) j.rawFmt(",\"table_rva\":{d},\"table_entries\":{d}", .{ m.table_rva, m.table_entries }) catch return RunError.WriteFailed;
        if (pinned) {
            j.raw(",\"checks\":[\"pinned_stable_enum\",\"call_argument_present\"]}}") catch return RunError.WriteFailed;
        } else {
            j.raw(",\"checks\":[\"unique_candidate\"]}}") catch return RunError.WriteFailed;
        }
    }
}

const FullOutput = struct {
    opts: *const cli.Options,
    pdb_path: []const u8,
    rsds: *const pe.RsdsInfo,
    info: *const pdb.PdbInfo,
    public_results: []const symbols.TargetResult,
    forensic_results: []const symbols.TargetResult,
    offset_results: []const analysis.OffsetResult,
    constant_results: []const analysis.ConstantResult,
};

fn emitFull(
    j: anytype,
    io: std.Io,
    start: std.Io.Timestamp,
    output: FullOutput,
) RunError!u8 {
    const el = elapsedFields(start, io);
    var missing: usize = 0;
    var ambiguous: usize = 0;
    for (output.public_results) |*r| {
        if (r.matches.items.len == 0) missing += 1;
        if (r.matches.items.len > 1) ambiguous += 1;
    }
    var offset_missing: usize = 0;
    var offset_ambiguous: usize = 0;
    for (output.offset_results) |*r| {
        if (r.matches.items.len == 0) offset_missing += 1;
        if (r.matches.items.len > 1) offset_ambiguous += 1;
    }
    var constant_missing: usize = 0;
    var constant_ambiguous: usize = 0;
    for (output.constant_results) |*r| {
        if (r.matches.items.len == 0) constant_missing += 1;
        if (r.matches.items.len > 1) constant_ambiguous += 1;
    }
    const symbols_offsets_complete = missing == 0 and ambiguous == 0 and offset_missing == 0 and offset_ambiguous == 0;
    const constants_complete = constant_missing == 0 and constant_ambiguous == 0;
    const ok = symbols_offsets_complete and constants_complete;
    var guid_buf: [38]u8 = undefined;
    j.raw("{\"ok\":") catch return RunError.WriteFailed;
    j.raw(if (ok) "true" else "false") catch return RunError.WriteFailed;
    if (!ok) {
        // Baseline priority: offsets > symbols > constants.
        if (offset_missing != 0 or offset_ambiguous != 0) {
            j.raw(",\"error_code\":\"missing_required_offsets\",\"message\":\"required Blender bridge offsets are incomplete\"") catch return RunError.WriteFailed;
        } else if (missing != 0 or ambiguous != 0) {
            j.raw(",\"error_code\":\"missing_required_symbols\",\"message\":\"required Blender bridge symbols are incomplete\"") catch return RunError.WriteFailed;
        } else {
            j.raw(",\"error_code\":\"missing_required_constants\",\"message\":\"required Blender bridge constants are incomplete\"") catch return RunError.WriteFailed;
        }
    }
    j.rawFmt(",\"elapsed_ms\":{d},\"elapsed_us\":{d},", .{ el.ms, el.us }) catch return RunError.WriteFailed;
    j.stringField("extractor_build", public.extractor_build) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.stringField("exe", output.opts.exe.?) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.stringField("pdb", output.pdb_path) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.stringField("embedded_pdb_path", output.rsds.pdbPath()) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.stringField("embedded_pdb_guid", output.rsds.formatGuid(&guid_buf)) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.uintField("embedded_pdb_age", output.rsds.age) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.stringField("pdb_guid", output.info.formatGuid(&guid_buf)) catch return RunError.WriteFailed;
    j.raw(",") catch return RunError.WriteFailed;
    j.uintField("pdb_age", output.info.age) catch return RunError.WriteFailed;
    j.rawFmt(",\"missing_count\":{d},\"ambiguous_count\":{d},\"offset_missing_count\":{d},\"offset_ambiguous_count\":{d},\"constant_missing_count\":{d},\"constant_ambiguous_count\":{d},", .{ missing, ambiguous, offset_missing, offset_ambiguous, constant_missing, constant_ambiguous }) catch return RunError.WriteFailed;
    j.raw("\"symbols\":{") catch return RunError.WriteFailed;
    try emitSymbolEntries(j, output.public_results, true);
    j.raw("},\"forensic_symbols\":{") catch return RunError.WriteFailed;
    try emitSymbolEntries(j, output.forensic_results, true);
    j.raw("},\"offsets\":{") catch return RunError.WriteFailed;
    try emitOffsetEntries(j, output.offset_results);
    j.raw("},\"constant_diagnostics\":{") catch return RunError.WriteFailed;
    try emitConstantDiagnostics(j, output.constant_results);
    j.raw("}") catch return RunError.WriteFailed;
    if (constants_complete) {
        j.raw(",\"constants\":{") catch return RunError.WriteFailed;
        try emitConstantEntries(j, output.constant_results);
        j.raw("}") catch return RunError.WriteFailed;
    }
    j.raw("}\n") catch return RunError.WriteFailed;
    return if (ok) exit_ok else exit_incomplete;
}
