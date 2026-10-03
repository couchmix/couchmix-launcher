//! hang: renders normally for 15 seconds (or 900 frames, whichever comes
//! first, so headless runs hang too), past the supervisor's 10s warm-up
//! grace after the first frame, then spins forever inside
//! wc_render(). The runner's main loop never gets control back, so the
//! heartbeat stops while the process keeps burning a core.

const wc = @import("wasmcart");

pub const panic = wc.panic;

const W = 320;
const H = 180;
const HANG_AFTER_MS = 15000.0;
const HANG_AFTER_FRAMES = 900;

const cart = wc.Cart(.{ .width = W, .height = H });

var spin: u32 = 0;

export fn wc_get_info() *wc.WcInfo {
    return cart.getInfo();
}

export fn wc_init() void {
    wc.logStr("hang: init, will hang after 15s");
}

export fn wc_render() void {
    if (cart.time.time_ms >= HANG_AFTER_MS or cart.time.frame >= HANG_AFTER_FRAMES) {
        wc.logStr("hang: hanging now");
        // Volatile so the loop can't be optimized away.
        const p: *volatile u32 = &spin;
        while (true) p.* +%= 1;
    }
    const shade: u8 = @truncate(cart.time.frame * 2);
    cart.clear(cart.rgb(shade, 40, 40));
}
