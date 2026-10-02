//! Test carts for the milestone 001 spike.
//!
//!   zig build --release   # probe, hang, crash, and memhog into zig-out/bin/
//!
//! Needs Zig 0.16 (the version wasmcart-zig pins).

const std = @import("std");

const CartSpec = struct {
    name: []const u8,
    // Declared wasm memory maximum in bytes. null keeps the linker default.
    max_memory: ?u64 = null,
};

const carts = [_]CartSpec{
    .{ .name = "probe" },
    .{ .name = "hang" },
    .{ .name = "crash" },
    // 4 GiB, the wasm32 ceiling, so the cgroup limit is what stops it.
    .{ .name = "memhog", .max_memory = 4 * 1024 * 1024 * 1024 },
};

pub fn build(b: *std.Build) void {
    const target = b.resolveTargetQuery(.{
        .cpu_arch = .wasm32,
        .os_tag = .freestanding,
    });
    const optimize = b.standardOptimizeOption(.{
        .preferred_optimize_mode = .ReleaseSmall,
    });

    const wasmcart = b.addModule("wasmcart", .{
        .root_source_file = b.path("src/wasmcart.zig"),
    });

    for (carts) |spec| {
        const mod = b.createModule(.{
            .root_source_file = b.path(b.fmt("src/{s}.zig", .{spec.name})),
            .target = target,
            .optimize = optimize,
            .strip = true,
        });
        mod.addImport("wasmcart", wasmcart);

        const cart = b.addExecutable(.{ .name = spec.name, .root_module = mod });
        cart.entry = .disabled;
        cart.rdynamic = true;
        if (spec.max_memory) |max| cart.max_memory = max;

        b.getInstallStep().dependOn(&b.addInstallArtifact(cart, .{}).step);
    }
}
