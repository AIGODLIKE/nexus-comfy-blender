// MSF 7.00 container: superblock, block map, scattered stream directory, and
// bounded per-stream random access. Only the 4096-byte BigMSF layout used by
// every official sample is supported; other legal block sizes fail
// explicitly instead of being misread.

const std = @import("std");
const limits = @import("limits.zig");

pub const MsfError = error{
    FileNotFound,
    FileTooLarge,
    Truncated,
    BadMagic,
    UnsupportedBlockSize,
    BadSuperblock,
    BadDirectory,
    DirectoryTooLarge,
    TooManyStreams,
    StreamTooLarge,
    BlockIndexOutOfRange,
    AliasedBlocks,
    Overflow,
    OutOfMemory,
};

const magic = "Microsoft C/C++ MSF 7.00\x0D\x0A\x1A\x44\x53\x00\x00\x00";
pub const block_size: u32 = limits.msf_block_size_supported;

pub const MsfFile = struct {
    file: std.Io.File,
    io: std.Io,
    num_blocks: u32,
    /// Byte length of every stream; 0xFFFFFFFF marks absent streams.
    stream_sizes: []u32,
    /// Flattened per-stream block lists, concatenated in stream order.
    stream_blocks: []u32,
    /// Start index of each stream inside `stream_blocks`.
    stream_block_offsets: []u64,

    pub fn open(allocator: std.mem.Allocator, io: std.Io, path: []const u8) MsfError!MsfFile {
        var file = std.Io.Dir.openFile(.cwd(), io, path, .{}) catch |err| switch (err) {
            error.FileNotFound => return MsfError.FileNotFound,
            else => return MsfError.Truncated,
        };
        errdefer file.close(io);
        const stat = file.stat(io) catch return MsfError.Truncated;
        const file_size = stat.size;
        if (file_size > limits.max_file_size) return MsfError.FileTooLarge;
        if (file_size < 56) return MsfError.Truncated;

        var super: [56]u8 = undefined;
        if ((file.readPositionalAll(io, &super, 0) catch return MsfError.Truncated) != 56) return MsfError.Truncated;
        if (!std.mem.eql(u8, super[0..32], magic)) return MsfError.BadMagic;
        const sb_block_size = std.mem.readInt(u32, super[32..36], .little);
        if (sb_block_size != block_size) return MsfError.UnsupportedBlockSize;
        const free_block_map = std.mem.readInt(u32, super[36..40], .little);
        const num_blocks = std.mem.readInt(u32, super[40..44], .little);
        const num_dir_bytes = std.mem.readInt(u32, super[44..48], .little);
        const block_map_addr = std.mem.readInt(u32, super[52..56], .little);
        if (num_blocks == 0 or num_blocks > limits.max_msf_blocks) return MsfError.BadSuperblock;
        const expected_file_size = std.math.mul(u64, num_blocks, block_size) catch return MsfError.Overflow;
        if (file_size != expected_file_size) return MsfError.BadSuperblock;
        if (free_block_map != 1 and free_block_map != 2) return MsfError.BadSuperblock;
        if (num_dir_bytes == 0 or num_dir_bytes > 64 << 20) return MsfError.DirectoryTooLarge;
        const num_dir_blocks = (num_dir_bytes + block_size - 1) / block_size;
        if (block_map_addr >= num_blocks) return MsfError.BadSuperblock;

        var materialized = try materializeDirectory(allocator, &file, io, num_dir_bytes, num_dir_blocks, block_map_addr, num_blocks);
        defer materialized.deinit(allocator);
        const directory = try parseStreamDirectory(allocator, materialized.bytes, num_blocks, materialized.reserved_blocks);

        return .{
            .file = file,
            .io = io,
            .num_blocks = num_blocks,
            .stream_sizes = directory.stream_sizes,
            .stream_blocks = directory.stream_blocks,
            .stream_block_offsets = directory.stream_block_offsets,
        };
    }

    const StreamDirectory = struct {
        stream_sizes: []u32,
        stream_blocks: []u32,
        stream_block_offsets: []u64,

        fn deinit(self: *StreamDirectory, allocator: std.mem.Allocator) void {
            allocator.free(self.stream_sizes);
            allocator.free(self.stream_blocks);
            allocator.free(self.stream_block_offsets);
        }
    };

    const MaterializedDirectory = struct {
        bytes: []u8,
        reserved_blocks: []u32,

        fn deinit(self: *MaterializedDirectory, allocator: std.mem.Allocator) void {
            allocator.free(self.reserved_blocks);
            allocator.free(self.bytes);
        }
    };

    fn materializeDirectory(
        allocator: std.mem.Allocator,
        file: *std.Io.File,
        io: std.Io,
        num_dir_bytes: u32,
        num_dir_blocks: u32,
        block_map_addr: u32,
        num_blocks: u32,
    ) MsfError!MaterializedDirectory {
        // Load the directory block list from the block-map block.
        const map_bytes = std.math.mul(u64, num_dir_blocks, 4) catch return MsfError.Overflow;
        if (map_bytes > block_size) return MsfError.DirectoryTooLarge;
        var map_buf: [block_size]u8 = undefined;
        if ((file.readPositionalAll(io, map_buf[0..@intCast(map_bytes)], @as(u64, block_map_addr) * block_size) catch return MsfError.Truncated) != map_bytes) return MsfError.Truncated;

        // Materialize the directory itself (bounded above).
        const dir_bytes = allocator.alloc(u8, num_dir_bytes) catch return MsfError.OutOfMemory;
        errdefer allocator.free(dir_bytes);
        const reserved_blocks = allocator.alloc(u32, num_dir_blocks + 4) catch return MsfError.OutOfMemory;
        errdefer allocator.free(reserved_blocks);
        reserved_blocks[0] = 0; // superblock
        reserved_blocks[1] = 1; // alternating free-page maps
        reserved_blocks[2] = 2;
        reserved_blocks[3] = block_map_addr;
        var written: u64 = 0;
        for (0..num_dir_blocks) |i| {
            const block_id = std.mem.readInt(u32, map_buf[i * 4 ..][0..4], .little);
            if (block_id >= num_blocks) return MsfError.BlockIndexOutOfRange;
            for (reserved_blocks[0 .. i + 4]) |reserved| {
                if (block_id == reserved) return MsfError.AliasedBlocks;
            }
            reserved_blocks[i + 4] = block_id;
            const want = @min(@as(u64, block_size), num_dir_bytes - written);
            if ((file.readPositionalAll(io, dir_bytes[written .. written + want], @as(u64, block_id) * block_size) catch return MsfError.Truncated) != want) return MsfError.Truncated;
            written += want;
        }
        return .{ .bytes = dir_bytes, .reserved_blocks = reserved_blocks };
    }

    fn parseStreamDirectory(allocator: std.mem.Allocator, dir_bytes: []const u8, num_blocks: u32, reserved_blocks: []const u32) MsfError!StreamDirectory {
        if (dir_bytes.len < 4) return MsfError.BadDirectory;
        const num_dir_bytes: u64 = dir_bytes.len;
        const num_streams = std.mem.readInt(u32, dir_bytes[0..4], .little);
        if (num_streams == 0 or num_streams > limits.max_streams) return MsfError.TooManyStreams;
        const sizes_end = std.math.add(u64, 4, std.math.mul(u64, num_streams, 4) catch return MsfError.Overflow) catch return MsfError.Overflow;
        if (sizes_end > num_dir_bytes) return MsfError.BadDirectory;

        var directory: StreamDirectory = .{
            .stream_sizes = allocator.alloc(u32, num_streams) catch return MsfError.OutOfMemory,
            .stream_blocks = &.{},
            .stream_block_offsets = &.{},
        };
        errdefer directory.deinit(allocator);
        for (directory.stream_sizes, 0..) |*s, i| {
            s.* = std.mem.readInt(u32, dir_bytes[4 + i * 4 ..][0..4], .little);
            if (s.* != 0xFFFFFFFF and s.* > limits.max_stream_bytes) return MsfError.StreamTooLarge;
        }
        var total_blocks: u64 = 0;
        for (directory.stream_sizes) |s| {
            if (s == 0xFFFFFFFF) continue;
            total_blocks += (s + block_size - 1) / block_size;
        }
        // Declared blocks can never exceed the file's block count: every
        // block index must be in range and non-aliased anyway.
        if (total_blocks > num_blocks) return MsfError.BadDirectory;
        const blocks_bytes_end = std.math.add(u64, sizes_end, std.math.mul(u64, total_blocks, 4) catch return MsfError.Overflow) catch return MsfError.Overflow;
        if (blocks_bytes_end > num_dir_bytes) return MsfError.BadDirectory;

        directory.stream_blocks = allocator.alloc(u32, @intCast(total_blocks)) catch return MsfError.OutOfMemory;
        directory.stream_block_offsets = allocator.alloc(u64, num_streams) catch return MsfError.OutOfMemory;
        try indexStreamBlocks(allocator, dir_bytes[sizes_end..], num_blocks, reserved_blocks, &directory);
        return directory;
    }

    test "stream blocks cannot alias MSF metadata blocks" {
        const allocator = std.testing.allocator;
        var directory_bytes = [_]u8{0} ** 12;
        std.mem.writeInt(u32, directory_bytes[0..4], 1, .little);
        std.mem.writeInt(u32, directory_bytes[4..8], block_size, .little);
        std.mem.writeInt(u32, directory_bytes[8..12], 5, .little);
        const reserved = [_]u32{ 0, 1, 2, 5 };
        try std.testing.expectError(
            MsfError.AliasedBlocks,
            parseStreamDirectory(allocator, &directory_bytes, 16, &reserved),
        );
    }

    fn indexStreamBlocks(
        allocator: std.mem.Allocator,
        block_list_bytes: []const u8,
        num_blocks: u32,
        reserved_blocks: []const u32,
        directory: *StreamDirectory,
    ) MsfError!void {
        // Validate every block index and reject cross-stream block aliasing.
        const seen = allocator.alloc(u8, (num_blocks + 7) / 8) catch return MsfError.OutOfMemory;
        defer allocator.free(seen);
        @memset(seen, 0);
        for (reserved_blocks) |block_id| {
            if (block_id >= num_blocks) return MsfError.BlockIndexOutOfRange;
            const byte = block_id >> 3;
            const bit: u3 = @intCast(block_id & 7);
            seen[byte] |= @as(u8, 1) << bit;
        }
        var cursor: u64 = 0;
        var flat: u64 = 0;
        for (0..directory.stream_sizes.len) |i| {
            directory.stream_block_offsets[i] = flat;
            const s = directory.stream_sizes[i];
            if (s == 0xFFFFFFFF) continue;
            const count = (@as(u64, s) + block_size - 1) / block_size;
            for (0..count) |j| {
                const block_id = std.mem.readInt(u32, block_list_bytes[cursor + j * 4 ..][0..4], .little);
                if (block_id >= num_blocks) return MsfError.BlockIndexOutOfRange;
                const byte = block_id >> 3;
                const bit: u3 = @intCast(block_id & 7);
                if (seen[byte] & (@as(u8, 1) << bit) != 0) return MsfError.AliasedBlocks;
                seen[byte] |= @as(u8, 1) << bit;
                directory.stream_blocks[flat] = block_id;
                flat += 1;
            }
            cursor += count * 4;
        }
    }

    pub fn close(self: *MsfFile, allocator: std.mem.Allocator) void {
        allocator.free(self.stream_block_offsets);
        allocator.free(self.stream_blocks);
        allocator.free(self.stream_sizes);
        self.file.close(self.io);
    }

    pub fn streamSize(self: *const MsfFile, index: u32) ?u32 {
        if (index >= self.stream_sizes.len) return null;
        const s = self.stream_sizes[index];
        if (s == 0xFFFFFFFF) return null;
        return s;
    }

    /// Read `buf.len` bytes of `stream` starting at `stream_offset`.
    /// Short reads are impossible for in-range requests; out-of-range
    /// requests fail structurally.
    pub fn readStream(self: *const MsfFile, index: u32, stream_offset: u64, buf: []u8) MsfError!void {
        const size = self.streamSize(index) orelse return MsfError.BadDirectory;
        if (buf.len > size or stream_offset > size - buf.len) return MsfError.BadDirectory;
        const base = self.stream_block_offsets[index];
        var done: u64 = 0;
        while (done < buf.len) {
            const absolute = stream_offset + done;
            const block_in_stream = absolute / block_size;
            const in_block: usize = @intCast(absolute % block_size);
            const want = @min(@as(u64, block_size) - in_block, buf.len - done);
            const block_id = self.stream_blocks[@intCast(base + block_in_stream)];
            const got = self.file.readPositionalAll(self.io, buf[done .. done + want], @as(u64, block_id) * block_size + in_block) catch return MsfError.Truncated;
            if (got != want) return MsfError.Truncated;
            done += want;
        }
    }

    /// Materialize a whole stream. Bounded by limits.max_stream_bytes.
    pub fn readWholeStream(self: *const MsfFile, allocator: std.mem.Allocator, index: u32) MsfError![]u8 {
        const size = self.streamSize(index) orelse return MsfError.BadDirectory;
        if (size > limits.max_stream_bytes) return MsfError.StreamTooLarge;
        const buf = allocator.alloc(u8, size) catch return MsfError.OutOfMemory;
        errdefer allocator.free(buf);
        try self.readStream(index, 0, buf);
        return buf;
    }
};
