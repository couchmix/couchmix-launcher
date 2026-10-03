//! probe: a cart for measuring what the player sees, hears, and presses.
//!
//! - Plays a steady 440 Hz tone, so any gap or pop on pause and resume is
//!   audible and shows up in a PipeWire recording.
//! - Logs every button change on every pad with the frame number and cart
//!   time. After a resume, any edge logged before the first new press is
//!   stale input that leaked through the pause.
//! - Logs a line every 60 frames so the log shows when frames stop and start.
//! - Logs each pad slot connecting and disconnecting.
//! - Rumbles a pad, both motors full, for as long as its A is held, re-armed
//!   every frame, so a rumble test can see it start, stop, and outlive a
//!   pause or not.
//! - Draws the pressed buttons as lit cells and a bar that moves every frame,
//!   so a frozen picture is obvious on the TV.

const std = @import("std");
const wc = @import("wasmcart");

pub const panic = wc.panic;

const W = 320;
const H = 180;
const RATE = 48000;

const cart = wc.Cart(.{
    .width = W,
    .height = H,
    .audio_cap = 8192,
    .audio_sample_rate = RATE,
});

var prev_buttons: [wc.MAX_PADS]u16 = @splat(0);
var prev_connected: [wc.MAX_PADS]u8 = @splat(0);
var rumbling: [wc.MAX_PADS]bool = @splat(false);
var phase: f32 = 0;
var samples_written: u64 = 0;

fn log(comptime fmt: []const u8, args: anytype) void {
    var buf: [160]u8 = undefined;
    const s = std.fmt.bufPrint(&buf, fmt, args) catch return;
    wc.logStr(s);
}

export fn wc_get_info() *wc.WcInfo {
    return cart.getInfo();
}

export fn wc_init() void {
    log("probe: init", .{});
}

fn fillAudio() void {
    // Keep the ring topped up to what cart time says should have played,
    // plus a small lead. The host drains the ring each frame.
    const target: u64 = @intFromFloat(cart.time.time_ms * RATE / 1000.0 + RATE / 30);
    var n: u32 = 0;
    while (samples_written < target and n < cart.audio_cap / 2) : (n += 1) {
        const v = @sin(phase) * 0.2;
        phase += 2.0 * std.math.pi * 440.0 / @as(f32, RATE);
        if (phase > 2.0 * std.math.pi) phase -= 2.0 * std.math.pi;
        cart.pushSample(v, v);
        samples_written += 1;
    }
}

export fn wc_render() void {
    const frame = cart.time.frame;

    for (cart.pads, 0..) |pad, i| {
        const now = pad.buttons;
        if (now != prev_buttons[i]) {
            log("probe: edge pad={d} frame={d} t={d:.1} buttons=0x{x:0>4} was=0x{x:0>4}", .{
                i, frame, cart.time.time_ms, now, prev_buttons[i],
            });
            prev_buttons[i] = now;
        }
        if (pad.connected != prev_connected[i]) {
            log("probe: slot pad={d} connected={d} frame={d}", .{ i, pad.connected, frame });
            prev_connected[i] = pad.connected;
        }
        const id: u32 = @intCast(i);
        const want = (now & wc.BTN_A) != 0;
        if (want) {
            wc.wc_pad_rumble(id, 1.0, 1.0, 100);
        } else if (rumbling[i]) {
            wc.wc_pad_rumble_stop(id);
        }
        if (want != rumbling[i]) {
            log("probe: rumble pad={d} on={d} frame={d} has={d}", .{
                i, @intFromBool(want), frame, wc.wc_pad_has_rumble(id),
            });
            rumbling[i] = want;
        }
    }

    if (frame % 60 == 0) {
        log("probe: alive frame={d} t={d:.1} delta={d:.2}", .{ frame, cart.time.time_ms, cart.time.delta_ms });
    }

    fillAudio();

    cart.clear(cart.rgb(16, 16, 32));

    // One row of 14 cells per pad, lit while that button is down.
    for (cart.pads, 0..) |pad, i| {
        const y: i32 = 20 + @as(i32, @intCast(i)) * 30;
        const base = if (pad.connected != 0) cart.rgb(60, 60, 80) else cart.rgb(30, 30, 40);
        var b: u5 = 0;
        while (b < 14) : (b += 1) {
            const lit = (pad.buttons & (@as(u16, 1) << @intCast(b))) != 0;
            cart.rect(16 + @as(i32, b) * 20, y, 16, 20, if (lit) cart.rgb(255, 200, 40) else base);
        }
    }

    // Moving bar: frozen frames are easy to spot.
    const x: i32 = @intCast(frame % W);
    cart.rect(x, H - 24, 8, 16, cart.rgb(80, 220, 120));
}
