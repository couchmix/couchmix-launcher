//! crash: traps on frame 10. The runner reports "cart trapped" and exits,
//! which is the fastest way to exercise repeated-failure detection.

const wc = @import("wasmcart");

pub const panic = wc.panic;

const cart = wc.Cart(.{ .width = 320, .height = 180 });

export fn wc_get_info() *wc.WcInfo {
    return cart.getInfo();
}

export fn wc_init() void {
    wc.logStr("crash: init, will trap on frame 10");
}

export fn wc_render() void {
    if (cart.time.frame >= 10) @trap();
    cart.clear(cart.rgb(40, 40, 120));
}
