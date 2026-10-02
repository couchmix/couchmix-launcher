//! memhog: declares a 4 GiB memory maximum, then grows linear memory by
//! 16 MiB per frame and writes to every page so it is actually resident.
//! Something outside the cart (the cgroup's MemoryMax) has to stop it.

const std = @import("std");
const wc = @import("wasmcart");

pub const panic = wc.panic;

const W = 320;
const H = 180;
const PAGE = 64 * 1024;
const GROW_PAGES = 256; // 16 MiB

const cart = wc.Cart(.{ .width = W, .height = H });

fn log(comptime fmt: []const u8, args: anytype) void {
    var buf: [128]u8 = undefined;
    const s = std.fmt.bufPrint(&buf, fmt, args) catch return;
    wc.logStr(s);
}

export fn wc_get_info() *wc.WcInfo {
    return cart.getInfo();
}

export fn wc_init() void {
    wc.logStr("memhog: init");
}

export fn wc_render() void {
    const old = @wasmMemoryGrow(0, GROW_PAGES);
    if (old < 0) {
        log("memhog: grow failed at {d} MiB", .{@wasmMemorySize(0) * PAGE / (1024 * 1024)});
        cart.clear(cart.rgb(200, 40, 40));
        return;
    }
    // Touch one byte per 4 KiB page of the new region.
    var addr: usize = @as(usize, @intCast(old)) * PAGE;
    const end = addr + GROW_PAGES * PAGE;
    while (addr < end) : (addr += 4096) {
        const p: *volatile u8 = @ptrFromInt(addr);
        p.* = 1;
    }
    const mib = @wasmMemorySize(0) * PAGE / (1024 * 1024);
    if (cart.time.frame % 8 == 0) log("memhog: {d} MiB", .{mib});
    const fill: u32 = @min(W, mib * W / 4096);
    cart.clear(cart.rgb(20, 20, 20));
    cart.rect(0, H / 2 - 10, fill, 20, cart.rgb(220, 120, 40));
}
