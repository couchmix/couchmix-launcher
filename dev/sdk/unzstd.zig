// Decode the verified SDK archive using the standard library in our pinned Zig.
// Global buffers keep the sliding window off the Windows process stack.
const std = @import("std");
const zstd = std.compress.zstd;
var input: [zstd.block_size_max]u8 = undefined;
var window: [zstd.default_window_len + zstd.block_size_max]u8 = undefined;
var output: [65536]u8 = undefined;

pub fn main() !void {
    var source = std.fs.File.stdin().readerStreaming(&input);
    var dest = std.fs.File.stdout().writerStreaming(&output);
    var decoder = zstd.Decompress.init(&source.interface, &window, .{});
    _ = decoder.reader.streamRemaining(&dest.interface) catch |err| return decoder.err orelse err;
    try dest.interface.flush();
}
