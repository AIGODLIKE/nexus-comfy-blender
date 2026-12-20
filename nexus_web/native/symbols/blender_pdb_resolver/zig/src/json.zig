// JSON emission: one UTF-8 object on stdout, streaming through a fixed
// buffer; a preallocated static fallback covers the OOM path without any
// further heap use.

const std = @import("std");

pub const JsonError = error{WriteFailed};

pub fn Writer(comptime OutType: type) type {
    return struct {
        out: OutType,

        const Self = @This();

        pub fn raw(self: *Self, bytes: []const u8) JsonError!void {
            self.out.writeAll(bytes) catch return JsonError.WriteFailed;
        }

        pub fn rawFmt(self: *Self, comptime fmt: []const u8, args: anytype) JsonError!void {
            self.out.print(fmt, args) catch return JsonError.WriteFailed;
        }

        /// Write a JSON string literal with full escaping. Bytes that are
        /// not valid UTF-8 are replaced so stdout always carries valid
        /// UTF-8 (diagnostic paths may originate from ANSI code pages).
        pub fn string(self: *Self, bytes: []const u8) JsonError!void {
            try self.raw("\"");
            var start: usize = 0;
            var i: usize = 0;
            while (i < bytes.len) {
                const b = bytes[i];
                var escape: ?[]const u8 = null;
                switch (b) {
                    '"' => escape = "\\\"",
                    '\\' => escape = "\\\\",
                    0x08 => escape = "\\b",
                    0x0C => escape = "\\f",
                    '\n' => escape = "\\n",
                    '\r' => escape = "\\r",
                    '\t' => escape = "\\t",
                    else => {},
                }
                if (escape) |esc| {
                    try self.raw(bytes[start..i]);
                    try self.raw(esc);
                    i += 1;
                    start = i;
                    continue;
                }
                if (b < 0x20) {
                    try self.raw(bytes[start..i]);
                    try self.rawFmt("\\u{x:0>4}", .{b});
                    i += 1;
                    start = i;
                    continue;
                }
                if (b < 0x80) {
                    i += 1;
                    continue;
                }
                // Validate multi-byte sequences; replace invalid ones.
                const seq_len = std.unicode.utf8ByteSequenceLength(b) catch {
                    try self.raw(bytes[start..i]);
                    try self.raw("\\uFFFD");
                    i += 1;
                    start = i;
                    continue;
                };
                const valid = blk: {
                    if (i + seq_len > bytes.len) break :blk false;
                    _ = std.unicode.utf8Decode(bytes[i .. i + seq_len]) catch break :blk false;
                    break :blk true;
                };
                if (!valid) {
                    try self.raw(bytes[start..i]);
                    try self.raw("\\uFFFD");
                    i += 1;
                    start = i;
                    continue;
                }
                i += seq_len;
            }
            try self.raw(bytes[start..]);
            try self.raw("\"");
        }

        pub fn key(self: *Self, name: []const u8) JsonError!void {
            try self.string(name);
            try self.raw(":");
        }

        pub fn uintField(self: *Self, name: []const u8, value: anytype) JsonError!void {
            try self.key(name);
            try self.rawFmt("{d}", .{value});
        }

        pub fn stringField(self: *Self, name: []const u8, value: []const u8) JsonError!void {
            try self.key(name);
            try self.string(value);
        }

        pub fn boolField(self: *Self, name: []const u8, value: bool) JsonError!void {
            try self.key(name);
            try self.raw(if (value) "true" else "false");
        }

        pub fn hex32(self: *Self, value: u32) JsonError!void {
            try self.rawFmt("\"0x{X:0>8}\"", .{value});
        }
    };
}

/// Static, allocation-free failure object for the OOM path. The extractor
/// writes this verbatim and exits with code 6 without touching the heap.
pub const oom_fallback_json: []const u8 =
    "{\"ok\":false,\"error_code\":\"unhandled_exception\",\"message\":\"out of memory\"}\n";

pub fn writeStaticFallback(io: std.Io) u8 {
    const stdout = std.Io.File.stdout();
    stdout.writeStreamingAll(io, oom_fallback_json) catch {};
    return 6;
}
