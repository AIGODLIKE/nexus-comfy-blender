// Strict command-line contract. Exactly four modes are valid; every other
// combination, duplication, missing value, or unknown flag is an argument
// error (the retired --dia-dll included).

const std = @import("std");

pub const CliError = error{BadArgs};

pub const Mode = enum {
    full_extract, // --exe [+ at most one of --pdb-dir | --pdb-path]
    identity_only, // --exe --identity-only
    validate_pdb, // --pdb-path --validate-pdb
    pdb_diagnostic, // --pdb-path
};

pub const Options = struct {
    mode: Mode,
    exe: ?[]const u8 = null,
    pdb_dir: ?[]const u8 = null,
    pdb_path: ?[]const u8 = null,
};

fn takeValue(iter: *std.process.Args.Iterator.Windows, seen: *bool) CliError![]const u8 {
    if (seen.*) return CliError.BadArgs; // duplicated value flag
    seen.* = true;
    return iter.next() orelse CliError.BadArgs; // missing value
}

pub fn parse(iter: *std.process.Args.Iterator.Windows) CliError!Options {
    // argv[0]
    _ = iter.next();

    var exe: ?[]const u8 = null;
    var pdb_dir: ?[]const u8 = null;
    var pdb_path: ?[]const u8 = null;
    var identity_only = false;
    var validate_pdb = false;
    var seen_exe = false;
    var seen_pdb_dir = false;
    var seen_pdb_path = false;

    while (iter.next()) |arg| {
        if (std.mem.eql(u8, arg, "--exe")) {
            exe = try takeValue(iter, &seen_exe);
        } else if (std.mem.eql(u8, arg, "--pdb-dir")) {
            pdb_dir = try takeValue(iter, &seen_pdb_dir);
        } else if (std.mem.eql(u8, arg, "--pdb-path")) {
            pdb_path = try takeValue(iter, &seen_pdb_path);
        } else if (std.mem.eql(u8, arg, "--identity-only")) {
            if (identity_only) return CliError.BadArgs;
            identity_only = true;
        } else if (std.mem.eql(u8, arg, "--validate-pdb")) {
            if (validate_pdb) return CliError.BadArgs;
            validate_pdb = true;
        } else {
            // Unknown flags (including --dia-dll) are hard failures.
            return CliError.BadArgs;
        }
    }

    if (pdb_dir != null and pdb_path != null) return CliError.BadArgs;
    if (identity_only and validate_pdb) return CliError.BadArgs;

    var opts: Options = .{ .mode = .full_extract, .exe = exe, .pdb_dir = pdb_dir, .pdb_path = pdb_path };
    if (identity_only) {
        if (exe == null or pdb_dir != null or pdb_path != null) return CliError.BadArgs;
        opts.mode = .identity_only;
        return opts;
    }
    if (validate_pdb) {
        if (pdb_path == null or exe != null or pdb_dir != null) return CliError.BadArgs;
        opts.mode = .validate_pdb;
        return opts;
    }
    if (exe != null) {
        opts.mode = .full_extract;
        return opts;
    }
    if (pdb_path != null) {
        opts.mode = .pdb_diagnostic;
        return opts;
    }
    return CliError.BadArgs;
}
