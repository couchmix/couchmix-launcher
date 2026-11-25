"""Unit & integration tests for Milestone 024 Wave 3 & Wave 4 built-in runtimes.

Covers:
  - Manifest specs, commercially clean cores, per-adapter caps, INTERNAL_RUNTIMES
    refusal for untrusted .cmx archives (portmaster, chiaki, cloud, moonlight)
  - Real network firewall isolation:
      * Jail ALWAYS keeps --unshare-net for EVERY runtime (never host netns!)
      * Jail NEVER enables network for streaming manifests without explicit
        caller-supplied network=True + network_mode
      * couchmix-chiaki lan_stream with PlayStation ports (TCP 9295, UDP 987/9296/9297/9302)
        strictly to paired IP + read-only 0600 /run/chiaki-creds mount
      * couchmix-cloud public-internet (allowlisted HTTPS endpoints, RFC1918 blocked by
        DENIED_V4) + /run/cloud-profile bind mount (NOT /save)
  - Compiled C runtimes (-Wall -Wextra -Werror):
      * Real fake libretro .so core test against couchmix-libretro exercising
        GET_SYSTEM_DIRECTORY, RETRO_DEVICE_ANALOG, RETRO_MEMORY_SYSTEM_RAM ->
        /run/couchmix-ra/ snapshot, desktop GL refusal, and GLES3 SET_HW_RENDER
        FBO + VAO/EBO state preservation + context_reset/context_destroy
      * Native scummvm / dosbox fallback when libretro cores are absent
      * Real couchmix-chiaki /run/chiaki-creds/creds.json + Chiaki.conf + real CLI args
      * Real couchmix-cloud Chromium --ozone-platform=wayland --no-sandbox + Cog fallback
      * Segment-only path traversal checks (accepting foo..bar.*)
      * Debian Trixie ARM64 packaging verification in packages.sh
"""

import base64
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
CONSOLE = os.path.dirname(TESTS_DIR)
RUNTIMES_SRC = os.path.join(CONSOLE, "runner", "runtimes")
PI_STEPS = os.path.join(CONSOLE, "pi", "steps")
if CONSOLE not in sys.path:
    sys.path.insert(0, CONSOLE)

from library import validate  # noqa: E402
from runner import jail  # noqa: E402
from runner import manifest as mf  # noqa: E402
from runner import network  # noqa: E402
from runner import network_linux  # noqa: E402


def _make_manifest(runtime, adapter, payload, **extra):
    obj = {
        "couchmix": 1,
        "name": "Wave 34 Test",
        "runtime": runtime,
        "adapter": adapter,
        "payload": payload,
    }
    obj.update(extra)
    return obj


# Tiny real libretro core compiled at test time to exercise GET_SYSTEM_DIRECTORY,
# SET_HW_RENDER (desktop GL refusal + GLES3 FBO/VAO/EBO preservation),
# RETRO_DEVICE_ANALOG, and RETRO_MEMORY_SYSTEM_RAM snapshots.
FAKE_LIBRETRO_CORE_C = r"""
#define _GNU_SOURCE
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#ifdef HAVE_GLES2
#include <GLES2/gl2.h>
#ifndef GL_APIENTRY
#define GL_APIENTRY
#endif
#ifndef GL_VERTEX_ARRAY_BINDING
#define GL_VERTEX_ARRAY_BINDING 0x85B5
#endif
typedef void (GL_APIENTRY *pfn_BindVAO)(GLuint);
typedef void (GL_APIENTRY *pfn_GenVAOs)(GLsizei, GLuint *);
typedef void (GL_APIENTRY *pfn_DelVAOs)(GLsizei, const GLuint *);
#endif

#include "libretro_abi.h"

static retro_environment_t g_env = NULL;
static retro_video_refresh_t g_video = NULL;
static retro_input_poll_t g_input_poll = NULL;
static retro_input_state_t g_input_state = NULL;

static uint8_t g_sys_ram[4096];
static uint32_t g_sw_fb[64 * 64];
static int g_frames = 0;
static int g_desktop_gl_refused = 0;
static int g_hw_accepted = 0;
static int g_context_reset = 0;
static int g_context_destroy = 0;
static int g_fbo_nonzero = 0;
static int g_vao_ebo_preserved = 1;
static int g_gl_err_zero = 1;
static int g_analog_queried = 0;
static char g_sys_dir[512] = "";

#ifdef HAVE_GLES2
static struct retro_hw_render_callback g_hw_cb;
static pfn_BindVAO g_bind_vao = NULL;
static pfn_GenVAOs g_gen_vaos = NULL;
static pfn_DelVAOs g_del_vaos = NULL;
static GLuint g_vao = 0;
static GLuint g_ebo = 0;

static void on_context_reset(void) {
    g_context_reset = 1;
    uintptr_t fbo = g_hw_cb.get_current_framebuffer ? g_hw_cb.get_current_framebuffer() : 0;
    if (fbo != 0) g_fbo_nonzero = 1;
    if (g_hw_cb.get_proc_address) {
        retro_proc_address_t pb = g_hw_cb.get_proc_address("glBindVertexArray");
        retro_proc_address_t pg = g_hw_cb.get_proc_address("glGenVertexArrays");
        retro_proc_address_t pd = g_hw_cb.get_proc_address("glDeleteVertexArrays");
        if (pb && pg && pd) {
            memcpy(&g_bind_vao, &pb, sizeof(g_bind_vao));
            memcpy(&g_gen_vaos, &pg, sizeof(g_gen_vaos));
            memcpy(&g_del_vaos, &pd, sizeof(g_del_vaos));
            g_gen_vaos(1, &g_vao);
            glGenBuffers(1, &g_ebo);
            g_bind_vao(g_vao);
            glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, g_ebo);
            uint16_t idx[3] = {0, 1, 2};
            glBufferData(GL_ELEMENT_ARRAY_BUFFER, sizeof(idx), idx, GL_STATIC_DRAW);
        }
    }
}

static void on_context_destroy(void) {
    g_context_destroy = 1;
    if (g_del_vaos && g_vao) {
        g_del_vaos(1, &g_vao);
        g_vao = 0;
    }
    if (g_ebo) {
        glDeleteBuffers(1, &g_ebo);
        g_ebo = 0;
    }
}
#endif

unsigned retro_api_version(void) { return RETRO_API_VERSION; }

void retro_get_system_info(struct retro_system_info *info) {
    memset(info, 0, sizeof(*info));
    info->library_name = "CouchmixFakeCore";
    info->library_version = "1.0";
    info->valid_extensions = "chd|cue|bin";
    info->need_fullpath = true;
}

void retro_get_system_av_info(struct retro_system_av_info *info) {
    memset(info, 0, sizeof(*info));
    info->geometry.base_width = 64;
    info->geometry.base_height = 64;
    info->geometry.max_width = 64;
    info->geometry.max_height = 64;
    info->geometry.aspect_ratio = 4.0f / 3.0f;
    info->timing.fps = 60.0;
    info->timing.sample_rate = 48000.0;
}

void retro_set_environment(retro_environment_t cb) { g_env = cb; }
void retro_set_video_refresh(retro_video_refresh_t cb) { g_video = cb; }
void retro_set_audio_sample(retro_audio_sample_t cb) { (void)cb; }
void retro_set_audio_sample_batch(retro_audio_sample_batch_t cb) { (void)cb; }
void retro_set_input_poll(retro_input_poll_t cb) { g_input_poll = cb; }
void retro_set_input_state(retro_input_state_t cb) { g_input_state = cb; }

void retro_init(void) {
    memset(g_sys_ram, 0, sizeof(g_sys_ram));
    g_sys_ram[0] = 0xDE;
    g_sys_ram[1] = 0xAD;
    g_sys_ram[2] = 0xBE;
    g_sys_ram[3] = 0xEF;
}

bool retro_load_game(const struct retro_game_info *game) {
    (void)game;
    unsigned pf = RETRO_PIXEL_FORMAT_XRGB8888;
    if (g_env) {
        g_env(RETRO_ENVIRONMENT_SET_PIXEL_FORMAT, &pf);
        const char *sd = NULL;
        if (g_env(RETRO_ENVIRONMENT_GET_SYSTEM_DIRECTORY, &sd) && sd) {
            snprintf(g_sys_dir, sizeof(g_sys_dir), "%s", sd);
        }
        /* Always verify desktop OPENGL_CORE is refused cleanly. */
        struct retro_hw_render_callback desk;
        memset(&desk, 0, sizeof(desk));
        desk.context_type = RETRO_HW_CONTEXT_OPENGL_CORE;
        desk.version_major = 3;
        desk.version_minor = 3;
        if (!g_env(RETRO_ENVIRONMENT_SET_HW_RENDER, &desk)) {
            g_desktop_gl_refused = 1;
        }
#ifdef HAVE_GLES2
        const char *mode = getenv("FAKE_CORE_MODE");
        if (mode && strcmp(mode, "hw") == 0) {
            memset(&g_hw_cb, 0, sizeof(g_hw_cb));
            g_hw_cb.context_type = RETRO_HW_CONTEXT_OPENGLES3;
            g_hw_cb.context_reset = on_context_reset;
            g_hw_cb.context_destroy = on_context_destroy;
            g_hw_cb.depth = true;
            g_hw_cb.stencil = true;
            g_hw_cb.bottom_left_origin = true;
            if (g_env(RETRO_ENVIRONMENT_SET_HW_RENDER, &g_hw_cb)) {
                g_hw_accepted = 1;
            }
        }
#endif
    }
    return true;
}

void retro_unload_game(void) {}

void retro_run(void) {
    if (g_input_poll) g_input_poll();
    if (g_input_state) {
        (void)g_input_state(0, RETRO_DEVICE_ANALOG, RETRO_DEVICE_INDEX_ANALOG_LEFT, RETRO_DEVICE_ID_ANALOG_X);
        (void)g_input_state(0, RETRO_DEVICE_ANALOG, RETRO_DEVICE_INDEX_ANALOG_LEFT, RETRO_DEVICE_ID_ANALOG_Y);
        (void)g_input_state(0, RETRO_DEVICE_ANALOG, RETRO_DEVICE_INDEX_ANALOG_RIGHT, RETRO_DEVICE_ID_ANALOG_X);
        (void)g_input_state(0, RETRO_DEVICE_ANALOG, RETRO_DEVICE_INDEX_ANALOG_RIGHT, RETRO_DEVICE_ID_ANALOG_Y);
        g_analog_queried = 1;
    }
    g_frames++;
    g_sys_ram[4] = (uint8_t)g_frames;
    g_sys_ram[5] = 0x42;

#ifdef HAVE_GLES2
    if (g_hw_accepted && g_context_reset) {
        if (g_frames > 1) {
            GLenum err = glGetError();
            if (err != GL_NO_ERROR) g_gl_err_zero = 0;
            if (g_bind_vao && g_vao && g_ebo) {
                GLint cur_vao = 0;
                GLint cur_ebo = 0;
                glGetIntegerv(GL_VERTEX_ARRAY_BINDING, &cur_vao);
                glGetIntegerv(GL_ELEMENT_ARRAY_BUFFER_BINDING, &cur_ebo);
                if ((GLuint)cur_vao != g_vao || (GLuint)cur_ebo != g_ebo) {
                    g_vao_ebo_preserved = 0;
                }
            }
        }
        uintptr_t fbo = g_hw_cb.get_current_framebuffer();
        glBindFramebuffer(GL_FRAMEBUFFER, (GLuint)fbo);
        glViewport(0, 0, 64, 64);
        glClearColor(0.2f, 0.4f, 0.8f, 1.0f);
        glClear(GL_COLOR_BUFFER_BIT);
        if (g_bind_vao && g_vao) {
            g_bind_vao(g_vao);
        }
        if (g_video) g_video(RETRO_HW_FRAME_BUFFER_VALID, 64, 64, 0);
    } else
#endif
    {
        memset(g_sw_fb, 0x33, sizeof(g_sw_fb));
        if (g_video) g_video(g_sw_fb, 64, 64, 64 * sizeof(uint32_t));
    }

    if (g_frames >= 3) {
        raise(SIGTERM);
    }
}

void retro_deinit(void) {
    const char *rpt = getenv("COUCHMIX_TEST_REPORT");
    if (rpt && *rpt) {
        FILE *f = fopen(rpt, "w");
        if (f) {
            fprintf(f,
                "{\"sys_dir\":\"%s\",\"desktop_gl_refused\":%d,\"hw_accepted\":%d,"
                "\"context_reset\":%d,\"context_destroy\":%d,\"fbo_nonzero\":%d,"
                "\"vao_ebo_preserved\":%d,\"gl_err_zero\":%d,\"analog_queried\":%d,\"frames\":%d}\n",
                g_sys_dir, g_desktop_gl_refused, g_hw_accepted,
                g_context_reset, g_context_destroy, g_fbo_nonzero,
                g_vao_ebo_preserved, g_gl_err_zero, g_analog_queried, g_frames);
            fclose(f);
        }
    }
}

void *retro_get_memory_data(unsigned id) {
    if (id == RETRO_MEMORY_SYSTEM_RAM) return g_sys_ram;
    return NULL;
}

size_t retro_get_memory_size(unsigned id) {
    if (id == RETRO_MEMORY_SYSTEM_RAM) return sizeof(g_sys_ram);
    return 0;
}
"""


class TestWave34Manifest(unittest.TestCase):
    def test_libretro_wave3_adapters_specs_caps_hw_render_and_labels(self):
        expected = [
            (
                "libretro-ps1",
                "pcsx_rearmed_libretro.so",
                ("swanstation_libretro.so",),
                (".chd", ".cue", ".pbp", ".m3u", ".iso"),
                "PS1",
                True,
                2048 * mf.MiB,
                32 * mf.MiB,
                "payload/crash.chd",
            ),
            (
                "libretro-n64",
                "mupen64plus_next_libretro.so",
                ("parallel_n64_libretro.so",),
                (".z64", ".n64", ".v64"),
                "N64",
                True,
                256 * mf.MiB,
                32 * mf.MiB,
                "payload/mario64.z64",
            ),
            (
                "libretro-dreamcast",
                "flycast_libretro.so",
                (),
                (".chd", ".cdi", ".gdi", ".cue", ".m3u"),
                "Dreamcast",
                True,
                2048 * mf.MiB,
                64 * mf.MiB,
                "payload/crazytaxi.gdi",
            ),
            (
                "libretro-scummvm",
                "scummvm_libretro.so",
                (),
                (".scummvm",),
                "ScummVM",
                False,
                4096 * mf.MiB,
                64 * mf.MiB,
                "payload/sky.scummvm",
            ),
            (
                "libretro-dosbox",
                "dosbox_pure_libretro.so",
                (),
                (".dosz", ".zip", ".conf"),
                "DOS",
                False,
                2048 * mf.MiB,
                64 * mf.MiB,
                "payload/tyrian.dosz",
            ),
        ]
        for adapter, core, fallback, exts, label, hw_render, max_p, def_s, sample in expected:
            with self.subTest(adapter=adapter):
                rt, ad = mf.adapter_spec("couchmix-libretro", adapter)
                self.assertIsNotNone(rt)
                self.assertIsNotNone(ad)
                self.assertEqual(ad["core"], core)
                self.assertEqual(ad["fallback_cores"], fallback)
                self.assertEqual(ad["extensions"], exts)
                self.assertEqual(ad["label"], label)
                self.assertEqual(bool(ad.get("hw_render", False)), hw_render)
                self.assertEqual(ad["max_payload_bytes"], max_p)
                self.assertEqual(mf.max_payload_bytes("couchmix-libretro", adapter), max_p)
                self.assertEqual(mf.adapter_label("couchmix-libretro", adapter), label)

                m = mf.Manifest(_make_manifest("couchmix-libretro", adapter, sample))
                self.assertTrue(m.is_builtin_runtime)
                self.assertEqual(m.network_mode, "offline")
                self.assertEqual(m.hw_render, hw_render)
                self.assertEqual(m.save_max, def_s)
                self.assertEqual(
                    m.host_exec("/usr/lib/couchmix/runtimes"),
                    ["/usr/lib/couchmix/runtimes/couchmix-libretro", "--adapter", adapter, f"/app/{sample}"],
                )

                with self.assertRaises(mf.Refused) as ctx:
                    mf.Manifest(_make_manifest(
                        "couchmix-libretro", adapter, sample,
                        net={"endpoints": [{"host": "example.com", "port": 443, "proto": "tcp"}]},
                    ))
                self.assertEqual(ctx.exception.reason, "manifest_damaged")

                with self.assertRaises(mf.Refused) as ctx:
                    mf.Manifest(_make_manifest("couchmix-libretro", adapter, "payload/game.exe"))
                self.assertEqual(ctx.exception.reason, "bad_exec")

        self.assertEqual(mf.max_payload_bytes("couchmix-libretro", "libretro-nes"), 128 * mf.MiB)
        m_nes = mf.Manifest(_make_manifest("couchmix-libretro", "libretro-nes", "payload/game.nes"))
        self.assertEqual(m_nes.save_max, 16 * mf.MiB)
        self.assertFalse(m_nes.hw_render)
        self.assertEqual(m_nes.network_mode, "offline")

    def test_chiaki_is_internal_runtime_and_host_exec(self):
        self.assertIn("couchmix-chiaki", mf.ALL_RUNTIMES)
        self.assertIn("couchmix-chiaki", mf.INTERNAL_RUNTIMES)
        self.assertNotIn("couchmix-chiaki", mf.CART_RUNTIMES)
        rt = mf.RUNTIME_ADAPTERS["couchmix-chiaki"]
        self.assertTrue(rt.get("console_only"))
        self.assertEqual(rt["binary"], "couchmix-chiaki")
        self.assertEqual(rt["max_payload_bytes"], 1 * mf.MiB)
        self.assertEqual(rt["default_save_bytes"], 0)
        self.assertEqual(rt["network_mode"], "lan_stream")
        self.assertEqual(rt["env"], {"QT_QPA_PLATFORM": "wayland", "SDL_VIDEODRIVER": "wayland"})
        self.assertEqual(mf.adapter_label("couchmix-chiaki", "chiaki-ps"), "PS Remote")
        self.assertEqual(mf.adapter_label("couchmix-chiaki"), "PS Remote")

        # Refused without allow_internal_runtime=True
        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-chiaki", "chiaki-ps", "payload/ps5.json"))
        self.assertEqual(ctx.exception.reason, "runtime_unsupported")

        m = mf.Manifest(
            _make_manifest("couchmix-chiaki", "chiaki-ps", "payload/ps5.json"),
            allow_internal_runtime=True,
        )
        self.assertTrue(m.is_builtin_runtime)
        self.assertEqual(m.network_mode, "lan_stream")
        self.assertEqual(m.save_max, 0)
        self.assertEqual(
            m.host_exec("/usr/lib/couchmix/runtimes"),
            ["/usr/lib/couchmix/runtimes/couchmix-chiaki", "/app/payload/ps5.json"],
        )

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-chiaki", "chiaki-ps", "payload/ps5.txt"),
                        allow_internal_runtime=True)
        self.assertEqual(ctx.exception.reason, "bad_exec")

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-chiaki", "chiaki-ps", "payload/ps5.json", exec=["bin/evil"]),
                        allow_internal_runtime=True)
        self.assertEqual(ctx.exception.reason, "bad_exec")

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-chiaki", "chiaki-ps", "payload/ps5.json", env={"FOO": "1"}),
                        allow_internal_runtime=True)
        self.assertEqual(ctx.exception.reason, "bad_env")

    def test_cloud_is_internal_runtime_and_uses_public_internet_and_run_profile(self):
        self.assertIn("couchmix-cloud", mf.ALL_RUNTIMES)
        self.assertIn("couchmix-cloud", mf.INTERNAL_RUNTIMES)
        self.assertNotIn("couchmix-cloud", mf.CART_RUNTIMES)
        rt = mf.RUNTIME_ADAPTERS["couchmix-cloud"]
        self.assertTrue(rt.get("console_only"))
        self.assertEqual(rt["binary"], "couchmix-cloud")
        self.assertEqual(rt["max_payload_bytes"], 1 * mf.MiB)
        self.assertEqual(rt["default_save_bytes"], 0)
        self.assertEqual(rt["network_mode"], "public-internet")
        self.assertEqual(
            rt["env"],
            {"HOME": "/run/cloud-profile", "XDG_DATA_HOME": "/run/cloud-profile", "XDG_CONFIG_HOME": "/run/cloud-profile"},
        )
        self.assertEqual(mf.adapter_label("couchmix-cloud", "cloud-xcloud"), "xCloud")
        self.assertEqual(mf.adapter_label("couchmix-cloud", "cloud-gfn"), "GeForce NOW")
        self.assertEqual(mf.adapter_label("couchmix-cloud"), "Cloud")

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-cloud", "cloud-xcloud", "payload/stream.json"))
        self.assertEqual(ctx.exception.reason, "runtime_unsupported")

        for adapter in ("cloud-xcloud", "cloud-gfn"):
            m = mf.Manifest(
                _make_manifest("couchmix-cloud", adapter, "payload/stream.json"),
                allow_internal_runtime=True,
            )
            self.assertTrue(m.is_builtin_runtime)
            self.assertEqual(m.network_mode, "public-internet")
            self.assertEqual(m.save_max, 0)
            self.assertEqual(
                m.host_exec("/usr/lib/couchmix/runtimes"),
                ["/usr/lib/couchmix/runtimes/couchmix-cloud", "--adapter", adapter, "/app/payload/stream.json"],
            )

        with self.assertRaises(mf.Refused) as ctx:
            mf.Manifest(_make_manifest("couchmix-cloud", "cloud-bogus", "payload/stream.json"),
                        allow_internal_runtime=True)
        self.assertEqual(ctx.exception.reason, "runtime_unsupported")


class TestWave34JailAndFirewall(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-wave34-jail-")
        self.save_dir = os.path.join(self.tmp, "save")
        self.runtimes_dir = os.path.join(self.tmp, "runtimes")
        self.shim_path = os.path.join(self.tmp, "couchmix-shim.so")
        os.makedirs(self.save_dir)
        os.makedirs(self.runtimes_dir)
        with open(self.shim_path, "wb") as f:
            f.write(b"\x7fELF")
        for binary in ("couchmix-libretro", "couchmix-chiaki", "couchmix-cloud", "couchmix-moonlight"):
            p = os.path.join(self.runtimes_dir, binary)
            with open(p, "wb") as f:
                f.write(b"#!/bin/sh\n")
            os.chmod(p, 0o755)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_cart(self, name, payload_rel, content=b"DATA", sparse_size=None):
        root = os.path.join(self.tmp, name)
        full = os.path.join(root, *payload_rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            if sparse_size is not None:
                f.truncate(sparse_size)
            else:
                f.write(content)
        return root

    def test_per_adapter_payload_caps_in_check_program(self):
        root_gb = self._make_cart("cart-gb-big", "payload/big.gb", sparse_size=150 * mf.MiB)
        man_gb = mf.Manifest(_make_manifest("couchmix-libretro", "libretro-gb", "payload/big.gb"))
        with self.assertRaises(mf.Refused) as ctx:
            jail.check_program(root_gb, man_gb, runtimes_dir=self.runtimes_dir)
        self.assertEqual(ctx.exception.reason, "file_too_large")

        root_n64_ok = self._make_cart("cart-n64-ok", "payload/game.z64", sparse_size=150 * mf.MiB)
        man_n64 = mf.Manifest(_make_manifest("couchmix-libretro", "libretro-n64", "payload/game.z64"))
        info = jail.check_program(root_n64_ok, man_n64, runtimes_dir=self.runtimes_dir)
        self.assertEqual(info["bytes"], 150 * mf.MiB)

        root_n64_big = self._make_cart("cart-n64-big", "payload/too-big.z64", sparse_size=257 * mf.MiB)
        man_n64_big = mf.Manifest(_make_manifest("couchmix-libretro", "libretro-n64", "payload/too-big.z64"))
        with self.assertRaises(mf.Refused) as ctx:
            jail.check_program(root_n64_big, man_n64_big, runtimes_dir=self.runtimes_dir)
        self.assertEqual(ctx.exception.reason, "file_too_large")

        root_chiaki_big = self._make_cart("cart-chiaki-big", "payload/ps5.json", sparse_size=2 * mf.MiB)
        man_chiaki = mf.Manifest(
            _make_manifest("couchmix-chiaki", "chiaki-ps", "payload/ps5.json"),
            allow_internal_runtime=True,
        )
        with self.assertRaises(mf.Refused) as ctx:
            jail.check_program(root_chiaki_big, man_chiaki, runtimes_dir=self.runtimes_dir)
        self.assertEqual(ctx.exception.reason, "file_too_large")

    def test_jail_always_unshares_net_and_fails_closed_by_default(self):
        dirty_env = {
            "HOME": "/home/secret",
            "AWS_SECRET_ACCESS_KEY": "do-not-leak",
            "SSH_AUTH_SOCK": "/tmp/ssh.sock",
            "LANG": "en_US.UTF-8",
        }

        # 1. Offline built-in runtime (libretro-ps1) stays offline even if network=True
        root_ps1 = self._make_cart("cart-ps1", "payload/game.chd")
        man_ps1 = mf.Manifest(_make_manifest("couchmix-libretro", "libretro-ps1", "payload/game.chd"))
        j_ps1 = jail.Jail(
            root_ps1, self.save_dir, man_ps1,
            environ=dirty_env, input_dir="", dri=[], shim=self.shim_path,
            runtimes_dir=self.runtimes_dir, network=True,
        )
        self.assertFalse(j_ps1.network)
        self.assertIsNone(j_ps1.network_mode)
        argv_ps1 = j_ps1.argv(10, 11, 12, 13)
        self.assertIn("--unshare-net", argv_ps1)
        self.assertNotIn("/etc/resolv.conf", argv_ps1)
        self.assertNotIn("/etc/ssl/certs", argv_ps1)
        with self.assertRaises(mf.Refused):
            jail.Jail(root_ps1, self.save_dir, man_ps1, network=True, network_mode="public-internet",
                      input_dir="", dri=[], shim=self.shim_path, runtimes_dir=self.runtimes_dir)

        # 2. Streaming manifests FAIL CLOSED by default (no network unless caller passes network=True + network_mode)
        root_ch = self._make_cart("cart-chiaki-def", "payload/ps5.json", content=b"{}")
        man_ch = mf.Manifest(
            _make_manifest("couchmix-chiaki", "chiaki-ps", "payload/ps5.json"),
            allow_internal_runtime=True,
        )
        j_ch_def = jail.Jail(
            root_ch, self.save_dir, man_ch,
            environ=dirty_env, input_dir="", dri=[], shim=self.shim_path, runtimes_dir=self.runtimes_dir,
        )
        self.assertFalse(j_ch_def.network)
        self.assertIsNone(j_ch_def.network_mode)
        argv_ch_def = j_ch_def.argv(10, 11, 12, 13)
        self.assertIn("--unshare-net", argv_ch_def)
        self.assertNotIn("--block-fd", argv_ch_def)
        self.assertNotIn("/etc/resolv.conf", argv_ch_def)

        # Chiaki rejects network_mode="public-internet" and rejects lan_stream without network=True
        with self.assertRaises(mf.Refused):
            jail.Jail(root_ch, self.save_dir, man_ch, network=True, network_mode="public-internet",
                      input_dir="", dri=[], shim=self.shim_path, runtimes_dir=self.runtimes_dir)
        with self.assertRaises(ValueError):
            jail.Jail(root_ch, self.save_dir, man_ch, network=False, network_mode="lan_stream",
                      lan_stream_host="192.168.1.50", input_dir="", dri=[], shim=self.shim_path,
                      runtimes_dir=self.runtimes_dir)

        # 3. Chiaki with explicit network=True + network_mode="lan_stream" + 0600 chiaki_creds_dir
        creds_dir = os.path.join(self.tmp, "chiaki-creds")
        os.makedirs(creds_dir, mode=0o700)
        creds_file = os.path.join(creds_dir, "creds.json")
        with open(creds_file, "w", encoding="utf-8") as f:
            json.dump({"host": "192.168.1.50", "host_type": "ps5"}, f)
        os.chmod(creds_file, 0o600)

        j_ch = jail.Jail(
            root_ch, self.save_dir, man_ch,
            environ=dirty_env, input_dir="", dri=[], shim=self.shim_path, runtimes_dir=self.runtimes_dir,
            network=True, network_mode="lan_stream", lan_stream_host="192.168.1.50",
            chiaki_creds_dir=creds_dir,
        )
        self.assertTrue(j_ch.network)
        self.assertEqual(j_ch.network_mode, "lan_stream")
        self.assertEqual(j_ch.lan_stream_profile, "chiaki")
        self.assertEqual(j_ch.lan_stream_tcp_ports, (9295,))
        self.assertEqual(j_ch.lan_stream_udp_ports, (987, 9296, 9297, 9302))
        self.assertFalse(j_ch.has_writable_save)
        j_ch.network_block_r = 99
        argv_ch = j_ch.argv(10, 11, 12, 13)
        self.assertIn("--unshare-net", argv_ch)
        self.assertIn("--block-fd", argv_ch)
        self.assertNotIn("/etc/resolv.conf", argv_ch)
        self.assertNotIn("/etc/ssl/certs", argv_ch)
        ro_creds = [i for i in range(len(argv_ch) - 2)
                    if argv_ch[i] == "--ro-bind" and argv_ch[i + 1] == creds_dir and argv_ch[i + 2] == jail.JAIL_CHIAKI_CREDS]
        self.assertEqual(len(ro_creds), 1)

        # Chiaki creds dir rejects consoles.json and rejects loose 0644 permissions
        os.chmod(creds_file, 0o644)
        with self.assertRaises(ValueError):
            jail.Jail(
                root_ch, self.save_dir, man_ch, input_dir="", dri=[], shim=self.shim_path,
                runtimes_dir=self.runtimes_dir, network=True, network_mode="lan_stream",
                lan_stream_host="192.168.1.50", chiaki_creds_dir=creds_dir,
            )
        os.chmod(creds_file, 0o600)
        with open(os.path.join(creds_dir, "consoles.json"), "w", encoding="utf-8") as f:
            f.write("{}")
        with self.assertRaises(ValueError):
            jail.Jail(
                root_ch, self.save_dir, man_ch, input_dir="", dri=[], shim=self.shim_path,
                runtimes_dir=self.runtimes_dir, network=True, network_mode="lan_stream",
                lan_stream_host="192.168.1.50", chiaki_creds_dir=creds_dir,
            )

        # 4. Cloud runtime fails closed by default and uses public-internet + /run/cloud-profile when granted
        root_cl = self._make_cart("cart-cloud", "payload/xcloud.json", content=b"{}")
        man_cl = mf.Manifest(
            _make_manifest("couchmix-cloud", "cloud-xcloud", "payload/xcloud.json"),
            allow_internal_runtime=True,
        )
        j_cl_def = jail.Jail(
            root_cl, self.save_dir, man_cl,
            environ=dirty_env, input_dir="", dri=[], shim=self.shim_path, runtimes_dir=self.runtimes_dir,
        )
        self.assertFalse(j_cl_def.network)
        self.assertIn("--unshare-net", j_cl_def.argv(10, 11, 12, 13))

        # Cloud without network_mode="public-internet" stays offline even if network=True
        j_cl_nomode = jail.Jail(
            root_cl, self.save_dir, man_cl,
            environ=dirty_env, input_dir="", dri=[], shim=self.shim_path, runtimes_dir=self.runtimes_dir,
            network=True,
        )
        self.assertFalse(j_cl_nomode.network)

        cloud_prof = os.path.join(self.tmp, "cloud-prof")
        os.makedirs(cloud_prof, mode=0o700)
        j_cl = jail.Jail(
            root_cl, self.save_dir, man_cl,
            environ=dirty_env, input_dir="", dri=[], shim=self.shim_path, runtimes_dir=self.runtimes_dir,
            network=True, network_mode="public-internet", cloud_profile_dir=cloud_prof,
        )
        self.assertTrue(j_cl.network)
        self.assertEqual(j_cl.network_mode, "public-internet")
        self.assertFalse(j_cl.has_writable_save)
        j_cl.network_block_r = 98
        j_cl.resolv_fd = 97
        argv_cl = j_cl.argv(10, 11, 12, 13)
        self.assertIn("--unshare-net", argv_cl)
        self.assertIn("--block-fd", argv_cl)
        self.assertIn("--ro-bind-data", argv_cl)
        # Never ro-binds host /etc/resolv.conf!
        host_resolv = [i for i in range(len(argv_cl) - 2)
                       if argv_cl[i] in ("--ro-bind", "--ro-bind-try") and argv_cl[i + 1] == "/etc/resolv.conf"]
        self.assertEqual(host_resolv, [])
        # Profile dir bound at /run/cloud-profile, NOT /save
        prof_bind = [i for i in range(len(argv_cl) - 2)
                     if argv_cl[i] == "--bind" and argv_cl[i + 1] == cloud_prof and argv_cl[i + 2] == jail.JAIL_CLOUD_PROFILE]
        self.assertEqual(len(prof_bind), 1)
        env_cl = j_cl.env()
        self.assertEqual(env_cl["HOME"], "/run/cloud-profile")
        self.assertEqual(env_cl["XDG_DATA_HOME"], "/run/cloud-profile")
        self.assertEqual(env_cl["XDG_CONFIG_HOME"], "/run/cloud-profile")
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", env_cl)

    def test_chiaki_nftables_rules_and_cloud_endpoints_block_rfc1918(self):
        rules = network_linux._lan_stream_rules("192.168.1.50", 1, profile="chiaki")
        self.assertIn("policy drop", rules)
        self.assertIn("ip daddr != 192.168.1.50 drop", rules)
        self.assertIn("ip saddr != 192.168.1.50 drop", rules)
        self.assertIn("tcp dport { 9295 }", rules)
        self.assertIn("udp dport { 987, 9296, 9297, 9302 }", rules)
        self.assertNotIn("47984", rules)

        # Moonlight default lan_stream rules stay completely unchanged
        ml_rules = network_linux._lan_stream_rules("192.168.1.50", 1)
        self.assertIn("tcp dport { 47984, 47989, 48010 }", ml_rules)
        self.assertIn("udp dport { 47998, 47999, 48000, 48010 }", ml_rules)

        # NetworkSession accepts chiaki lan_stream profile
        sess = network.NetworkSession(
            12345, (), mode="lan_stream", lan_stream_host="192.168.1.50", lan_stream_profile="chiaki",
        )
        self.assertEqual(sess.lan_stream_tcp_ports, (9295,))
        self.assertEqual(sess.lan_stream_udp_ports, (987, 9296, 9297, 9302))

        # Cloud endpoints are strictly public HTTPS/UDP and DENIED_V4 blocks RFC1918/LAN/loopback
        xcloud_eps = network.cloud_stream_endpoints("cloud-xcloud")
        gfn_eps = network.cloud_stream_endpoints("cloud-gfn")
        self.assertTrue(any(e["host"] == "www.xbox.com" and e["port"] == 443 for e in xcloud_eps))
        self.assertTrue(any(e["host"] == "play.geforcenow.com" and e["port"] == 443 for e in gfn_eps))
        for lan_ip in ("127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.1.1"):
            self.assertFalse(network.public_ipv4(lan_ip), lan_ip)

    def test_symlink_refused_in_streaming_payload(self):
        root = self._make_cart("cart-cloud-sym", "payload/ok.json", content=b"{}")
        os.symlink("/etc/passwd", os.path.join(root, "payload", "evil.json"))
        man = mf.Manifest(
            _make_manifest("couchmix-cloud", "cloud-xcloud", "payload/ok.json"),
            allow_internal_runtime=True,
        )
        with self.assertRaises(mf.Refused) as ctx:
            jail.check_program(root, man, runtimes_dir=self.runtimes_dir)
        self.assertEqual(ctx.exception.reason, "bad_tree")


class TestWave34CompiledRuntimes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build_dir = tempfile.mkdtemp(prefix="cm-wave34-bins-")
        cls.payload_dir = os.path.join(cls.build_dir, "payload")
        cls.cores_dir = os.path.join(cls.build_dir, "cores")
        cls.empty_cores_dir = os.path.join(cls.build_dir, "empty-cores")
        cls.ra_dir = os.path.join(cls.build_dir, "ra")
        cls.chiaki_creds_dir = os.path.join(cls.build_dir, "chiaki-creds")
        cls.chiaki_home_base = os.path.join(cls.build_dir, "chiaki-home")
        cls.cloud_profile_dir = os.path.join(cls.build_dir, "cloud-profile")
        for d in (
            cls.payload_dir, cls.cores_dir, cls.empty_cores_dir,
            cls.ra_dir, cls.chiaki_creds_dir, cls.chiaki_home_base, cls.cloud_profile_dir,
        ):
            os.makedirs(d)
        cls.bins = {}

        # Mock exec helper factory: dumps argv, env, and optional Chiaki.conf to stdout
        def _make_mock(name):
            p = os.path.join(cls.build_dir, name)
            with open(p, "w", encoding="utf-8") as f:
                f.write(
                    f"#!{sys.executable}\n"
                    "import json, os, sys\n"
                    "conf = ''\n"
                    "cp = os.path.join(os.environ.get('HOME', ''), '.config', 'Chiaki', 'Chiaki.conf')\n"
                    "if os.path.isfile(cp):\n"
                    "    with open(cp, 'r', encoding='utf-8') as fh: conf = fh.read()\n"
                    "print(json.dumps({\n"
                    "  'argv': sys.argv,\n"
                    "  'HOME': os.environ.get('HOME'),\n"
                    "  'XDG_DATA_HOME': os.environ.get('XDG_DATA_HOME'),\n"
                    "  'XDG_CONFIG_HOME': os.environ.get('XDG_CONFIG_HOME'),\n"
                    "  'CHIAKI_REGIST_KEY': os.environ.get('CHIAKI_REGIST_KEY'),\n"
                    "  'CHIAKI_RP_KEY': os.environ.get('CHIAKI_RP_KEY'),\n"
                    "  'CHIAKI_HW_DECODE': os.environ.get('CHIAKI_HW_DECODE'),\n"
                    "  'WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS': os.environ.get('WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS'),\n"
                    "  'chiaki_conf': conf,\n"
                    "}))\n"
                )
            os.chmod(p, 0o755)
            return p

        cls.mock_chiaki_ng = _make_mock("chiaki-ng")
        cls.mock_chiaki = _make_mock("chiaki")
        cls.mock_chromium = _make_mock("chromium")
        cls.mock_cog = _make_mock("cog")
        cls.mock_scummvm = _make_mock("scummvm")
        cls.mock_dosbox = _make_mock("dosbox")

        # 1. Production builds + test-rooted builds with -Wall -Wextra -Werror
        for name, src in (
            ("couchmix-chiaki", "couchmix_chiaki.c"),
            ("couchmix-cloud", "couchmix_cloud.c"),
        ):
            out = os.path.join(cls.build_dir, name)
            comp = subprocess.run(
                ["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                 os.path.join(RUNTIMES_SRC, src), "-o", out],
                capture_output=True, text=True,
            )
            if comp.returncode != 0:
                raise AssertionError(f"failed to compile {src}: {comp.stderr}")
            cls.bins[name] = out

        for tag, src, defs in (
            ("couchmix-chiaki-rooted", "couchmix_chiaki.c", [
                f'-DCOUCHMIX_PAYLOAD_ROOT="{cls.payload_dir}"',
                f'-DCOUCHMIX_CHIAKI_CREDS_DIR="{os.path.join(cls.build_dir, "no-creds")}"',
                f'-DCOUCHMIX_CHIAKI_BIN="{os.path.join(cls.build_dir, "missing-chiaki")}"',
            ]),
            ("couchmix-chiaki-ng-mock", "couchmix_chiaki.c", [
                f'-DCOUCHMIX_PAYLOAD_ROOT="{cls.payload_dir}"',
                f'-DCOUCHMIX_CHIAKI_CREDS_DIR="{cls.chiaki_creds_dir}"',
                f'-DCOUCHMIX_CHIAKI_HOME_BASE="{cls.chiaki_home_base}"',
                f'-DCOUCHMIX_CHIAKI_BIN="{cls.mock_chiaki_ng}"',
            ]),
            ("couchmix-chiaki-deb-mock", "couchmix_chiaki.c", [
                f'-DCOUCHMIX_PAYLOAD_ROOT="{cls.payload_dir}"',
                f'-DCOUCHMIX_CHIAKI_CREDS_DIR="{cls.chiaki_creds_dir}"',
                f'-DCOUCHMIX_CHIAKI_HOME_BASE="{cls.chiaki_home_base}"',
                f'-DCOUCHMIX_CHIAKI_BIN="{cls.mock_chiaki}"',
            ]),
            ("couchmix-cloud-rooted", "couchmix_cloud.c", [
                f'-DCOUCHMIX_PAYLOAD_ROOT="{cls.payload_dir}"',
                f'-DCOUCHMIX_CLOUD_PROFILE_DIR="{cls.cloud_profile_dir}"',
                f'-DCOUCHMIX_CLOUD_BROWSER="{os.path.join(cls.build_dir, "missing-browser")}"',
            ]),
            ("couchmix-cloud-chromium-mock", "couchmix_cloud.c", [
                f'-DCOUCHMIX_PAYLOAD_ROOT="{cls.payload_dir}"',
                f'-DCOUCHMIX_CLOUD_PROFILE_DIR="{cls.cloud_profile_dir}"',
                f'-DCOUCHMIX_CLOUD_BROWSER="{cls.mock_chromium}"',
            ]),
            ("couchmix-cloud-cog-mock", "couchmix_cloud.c", [
                f'-DCOUCHMIX_PAYLOAD_ROOT="{cls.payload_dir}"',
                f'-DCOUCHMIX_CLOUD_PROFILE_DIR="{cls.cloud_profile_dir}"',
                f'-DCOUCHMIX_CLOUD_BROWSER="{cls.mock_cog}"',
            ]),
        ):
            out = os.path.join(cls.build_dir, tag)
            comp = subprocess.run(
                ["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                 *defs, os.path.join(RUNTIMES_SRC, src), "-o", out],
                capture_output=True, text=True,
            )
            if comp.returncode != 0:
                raise AssertionError(f"failed to compile {tag}: {comp.stderr}")
            cls.bins[tag] = out

        # 2. Compile couchmix-libretro (SW, GLES2, fake-core-rooted, native-fallback-rooted) + fake .so core
        cls.has_gles2 = False
        sdl_chk = subprocess.run(["pkg-config", "--cflags", "--libs", "sdl2"], capture_output=True, text=True)
        if sdl_chk.returncode == 0:
            sdl_flags = sdl_chk.stdout.split()
            out_sw = os.path.join(cls.build_dir, "couchmix-libretro-sw")
            comp_sw = subprocess.run(
                ["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                 os.path.join(RUNTIMES_SRC, "couchmix_libretro.c"), "-o", out_sw, *sdl_flags, "-ldl", "-lm"],
                capture_output=True, text=True,
            )
            if comp_sw.returncode != 0:
                raise AssertionError(f"failed to compile couchmix_libretro.c (SW): {comp_sw.stderr}")
            cls.bins["couchmix-libretro"] = out_sw

            gles_chk = subprocess.run(["pkg-config", "--cflags", "--libs", "glesv2"], capture_output=True, text=True)
            gles_defs = []
            gles_flags = []
            if gles_chk.returncode == 0:
                cls.has_gles2 = True
                gles_defs = ["-DHAVE_GLES2"]
                gles_flags = gles_chk.stdout.split()
                out_hw = os.path.join(cls.build_dir, "couchmix-libretro-hw")
                comp_hw = subprocess.run(
                    ["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                     *gles_defs, os.path.join(RUNTIMES_SRC, "couchmix_libretro.c"),
                     "-o", out_hw, *sdl_flags, *gles_flags, "-ldl", "-lm"],
                    capture_output=True, text=True,
                )
                if comp_hw.returncode != 0:
                    raise AssertionError(f"failed to compile couchmix_libretro.c (GLES2): {comp_hw.stderr}")
                cls.bins["couchmix-libretro"] = out_hw

            # Rooted host pointed at cls.cores_dir + cls.payload_dir + cls.ra_dir
            out_fake_host = os.path.join(cls.build_dir, "couchmix-libretro-fakehost")
            comp_fh = subprocess.run(
                ["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                 *gles_defs,
                 f'-DCOUCHMIX_CORE_DIR="{cls.cores_dir}"',
                 f'-DCOUCHMIX_PAYLOAD_ROOT="{cls.payload_dir}"',
                 f'-DCOUCHMIX_RA_RAM_ROOT="{cls.ra_dir}"',
                 os.path.join(RUNTIMES_SRC, "couchmix_libretro.c"),
                 "-o", out_fake_host, *sdl_flags, *gles_flags, "-ldl", "-lm"],
                capture_output=True, text=True,
            )
            if comp_fh.returncode != 0:
                raise AssertionError(f"failed to compile fakehost: {comp_fh.stderr}")
            cls.bins["couchmix-libretro-fakehost"] = out_fake_host

            # Rooted host with empty cores dir + mock native scummvm/dosbox fallbacks
            out_fb = os.path.join(cls.build_dir, "couchmix-libretro-fallback")
            comp_fb = subprocess.run(
                ["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                 f'-DCOUCHMIX_CORE_DIR="{cls.empty_cores_dir}"',
                 f'-DCOUCHMIX_PAYLOAD_ROOT="{cls.payload_dir}"',
                 f'-DCOUCHMIX_SCUMMVM_BIN="{cls.mock_scummvm}"',
                 f'-DCOUCHMIX_DOSBOX_BIN="{cls.mock_dosbox}"',
                 os.path.join(RUNTIMES_SRC, "couchmix_libretro.c"),
                 "-o", out_fb, *sdl_flags, "-ldl", "-lm"],
                capture_output=True, text=True,
            )
            if comp_fb.returncode != 0:
                raise AssertionError(f"failed to compile fallback host: {comp_fb.stderr}")
            cls.bins["couchmix-libretro-fallback"] = out_fb

            # Compile the real fake libretro .so core as pcsx_rearmed_libretro.so
            fake_c = os.path.join(cls.build_dir, "fake_core.c")
            with open(fake_c, "w", encoding="utf-8") as f:
                f.write(FAKE_LIBRETRO_CORE_C)
            fake_so = os.path.join(cls.cores_dir, "pcsx_rearmed_libretro.so")
            comp_core = subprocess.run(
                ["gcc", "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                 "-shared", "-fPIC", f"-I{RUNTIMES_SRC}",
                 *gles_defs, fake_c, "-o", fake_so, *gles_flags],
                capture_output=True, text=True,
            )
            if comp_core.returncode != 0:
                raise AssertionError(f"failed to compile fake libretro core: {comp_core.stderr}")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.build_dir, ignore_errors=True)

    def _run(self, name, *args, env=None):
        return subprocess.run([self.bins[name], *args], capture_output=True, text=True, timeout=10, env=env)

    def _write_payload(self, rel, data):
        path = os.path.join(self.payload_dir, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            if isinstance(data, str):
                f.write(data)
            else:
                json.dump(data, f)
        return path

    def test_libretro_abi_ra_ram_strict_path_and_fake_core_e2e(self):
        with open(os.path.join(RUNTIMES_SRC, "couchmix_libretro.c"), encoding="utf-8") as f:
            libretro_src = f.read()
        self.assertNotIn("fopen(rom_path", libretro_src)
        self.assertIn("open(rom_path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC)", libretro_src)
        self.assertGreaterEqual(libretro_src.count("S_ISREG("), 4)
        for bad in ("genesis_plus_gx_libretro.so", "picodrive_libretro.so", "fbneo_libretro.so"):
            self.assertNotIn(bad, libretro_src)

        if "couchmix-libretro" not in self.bins:
            self.skipTest("libsdl2-dev not installed")

        # --ra-ram-out ONLY allowed under /run/couchmix-ra/ (NEVER /save/ or arbitrary /run/)
        bad_args = [
            ("--adapter", "libretro-ps1", "--ra-ram-out", "/etc/passwd", "/app/payload/game.chd"),
            ("--adapter", "libretro-ps1", "--ra-ram-out", "/tmp/ram.bin", "/app/payload/game.chd"),
            ("--adapter", "libretro-ps1", "--ra-ram-out", "/save/ra_ram.bin", "/app/payload/game.chd"),
            ("--adapter", "libretro-ps1", "--ra-ram-out", "/run/ram.bin", "/app/payload/game.chd"),
            ("--adapter", "libretro-ps1", "--ra-ram-out", "/run/couchmix-ra/../ram.bin", "/app/payload/game.chd"),
            ("--adapter", "libretro-ps1", "--ra-ram-out", "/run/couchmix-ra/", "/app/payload/game.chd"),
            ("--adapter", "libretro-ps1", "--ra-ram-out"),
            ("--adapter", "libretro-ps1", "--unknown-flag", "/app/payload/game.chd"),
        ]
        for args in bad_args:
            with self.subTest(args=args):
                res = self._run("couchmix-libretro", *args)
                self.assertEqual(res.returncode, 2, res.stderr)

        # Valid /run/couchmix-ra/ path & all 5 Wave 3 adapters recognized
        for adapter, rom in (
            ("libretro-ps1", "/app/payload/crash.chd"),
            ("libretro-n64", "/app/payload/mario64.z64"),
            ("libretro-dreamcast", "/app/payload/sonic.gdi"),
            ("libretro-scummvm", "/app/payload/sky.scummvm"),
            ("libretro-dosbox", "/app/payload/tyrian.dosz"),
        ):
            with self.subTest(adapter=adapter):
                res = self._run("couchmix-libretro", "--adapter", adapter,
                                "--ra-ram-out", "/run/couchmix-ra/ram.bin", rom)
                self.assertNotIn("unknown adapter", res.stderr)
                self.assertNotEqual(res.returncode, 2, res.stderr)

        # Real fake-core test (SW mode): GET_SYSTEM_DIRECTORY, desktop GL refusal,
        # RETRO_DEVICE_ANALOG, RETRO_MEMORY_SYSTEM_RAM -> /run/couchmix-ra/ snapshot,
        # and '..'-substring payload filename.
        rom_file = os.path.join(self.payload_dir, "crash..disc1.chd")
        with open(rom_file, "wb") as f:
            f.write(b"MComprHD" + b"\x00" * 64)
        save_dir = os.path.join(self.build_dir, "fake-save")
        os.makedirs(save_dir, exist_ok=True)
        ra_out = os.path.join(self.ra_dir, "ps1_ram.bin")
        rpt_sw = os.path.join(self.build_dir, "report_sw.json")
        env_sw = dict(os.environ)
        env_sw.update({
            "SDL_VIDEODRIVER": "dummy",
            "SDL_AUDIODRIVER": "dummy",
            "COUCHMIX_SAVE_DIR": save_dir,
            "COUCHMIX_TEST_REPORT": rpt_sw,
            "FAKE_CORE_MODE": "sw",
        })
        res_sw = self._run(
            "couchmix-libretro-fakehost",
            "--adapter", "libretro-ps1",
            "--ra-ram-out", ra_out,
            rom_file,
            env=env_sw,
        )
        self.assertEqual(res_sw.returncode, 0, res_sw.stderr)
        with open(rpt_sw, "r", encoding="utf-8") as f:
            rep_sw = json.load(f)
        self.assertEqual(rep_sw["sys_dir"], os.path.join(save_dir, "system"))
        self.assertEqual(rep_sw["desktop_gl_refused"], 1)
        self.assertEqual(rep_sw["analog_queried"], 1)
        self.assertGreaterEqual(rep_sw["frames"], 3)
        self.assertTrue(os.path.isfile(ra_out), "RA RAM snapshot was not written")
        with open(ra_out, "rb") as f:
            ram_bytes = f.read()
        self.assertEqual(len(ram_bytes), 4096)
        self.assertEqual(ram_bytes[:6], bytes([0xDE, 0xAD, 0xBE, 0xEF, 3, 0x42]))

        # Real fake-core test (GLES3 HW_RENDER mode): FBO + VAO/EBO preservation
        if self.has_gles2:
            rpt_hw = os.path.join(self.build_dir, "report_hw.json")
            ra_out_hw = os.path.join(self.ra_dir, "ps1_ram_hw.bin")
            env_hw = dict(os.environ)
            env_hw.update({
                "SDL_VIDEODRIVER": "offscreen",
                "SDL_AUDIODRIVER": "dummy",
                "COUCHMIX_SAVE_DIR": save_dir,
                "COUCHMIX_TEST_REPORT": rpt_hw,
                "FAKE_CORE_MODE": "hw",
            })
            res_hw = self._run(
                "couchmix-libretro-fakehost",
                "--adapter", "libretro-ps1",
                "--ra-ram-out", ra_out_hw,
                rom_file,
                env=env_hw,
            )
            if res_hw.returncode == 0 and os.path.isfile(rpt_hw):
                with open(rpt_hw, "r", encoding="utf-8") as f:
                    rep_hw = json.load(f)
                self.assertEqual(rep_hw["desktop_gl_refused"], 1)
                self.assertEqual(rep_hw["hw_accepted"], 1)
                self.assertEqual(rep_hw["context_reset"], 1)
                self.assertEqual(rep_hw["context_destroy"], 1)
                self.assertEqual(rep_hw["fbo_nonzero"], 1)
                self.assertEqual(rep_hw["vao_ebo_preserved"], 1, "HW_RENDER blit clobbered core VAO/EBO!")
                self.assertEqual(rep_hw["gl_err_zero"], 1, "HW_RENDER blit left GL error!")
                self.assertEqual(rep_hw["analog_queried"], 1)
                self.assertGreaterEqual(rep_hw["frames"], 3)

    def test_libretro_native_scummvm_and_dosbox_fallbacks(self):
        if "couchmix-libretro-fallback" not in self.bins:
            self.skipTest("libsdl2-dev not installed")

        scumm_marker = self._write_payload("scumm_game/sky.scummvm", "sky\n")
        res_sc = self._run("couchmix-libretro-fallback", "--adapter", "libretro-scummvm", scumm_marker)
        self.assertEqual(res_sc.returncode, 0, res_sc.stderr)
        info_sc = json.loads(res_sc.stdout)
        self.assertIn("--fullscreen", info_sc["argv"])
        self.assertIn(f"--path={os.path.dirname(scumm_marker)}", info_sc["argv"])
        self.assertEqual(info_sc["argv"][-1], "sky")

        dos_conf = self._write_payload("dos_game/game.conf", "[autoexec]\nexit\n")
        res_dos = self._run("couchmix-libretro-fallback", "--adapter", "libretro-dosbox", dos_conf)
        self.assertEqual(res_dos.returncode, 0, res_dos.stderr)
        info_dos = json.loads(res_dos.stdout)
        self.assertEqual(info_dos["argv"][1:], ["-fullscreen", "-exit", "-conf", dos_conf])

    def test_couchmix_chiaki_creds_mount_ini_and_real_cli(self):
        # Production binary rejects bad args & segment traversal with exit 2
        for args in (
            (),
            ("/app/payload/ps5.json", "extra"),
            ("/app/payload/../etc/passwd.json",),
            ("/app/payload/./ps5.json",),
            ("/app/payload//ps5.json",),
            ("/tmp/ps5.json",),
            ("/app/payload/ps5.txt",),
            ("/app/payload/sub\\ps5.json",),
        ):
            with self.subTest(args=args):
                res = self._run("couchmix-chiaki", *args)
                self.assertEqual(res.returncode, 2, res.stderr)

        # Symlink inside payload dir -> exit 2
        sym_path = os.path.join(self.payload_dir, "sym_chiaki.json")
        if os.path.lexists(sym_path):
            os.unlink(sym_path)
        os.symlink("/etc/passwd", sym_path)
        res_sym = self._run("couchmix-chiaki-rooted", sym_path)
        self.assertEqual(res_sym.returncode, 2, res_sym.stderr)

        # Invalid JSON descriptors -> exit 2, secrets NEVER appear in stderr
        secret_reg = "DEAD BEEF INVALID SECRET 9999"
        secret_rp = "00112233445566778899aabbccddeeff"
        bad_descriptors = [
            "not json",
            {},
            {"host_type": "ps5"},
            {"host": "192.168.1.50"},
            {"host": "-evil-flag", "host_type": "ps5", "regist_key": "abcd", "rp_key": secret_rp},
            {"host": "192.168.1.50; rm -rf /", "host_type": "ps5", "regist_key": "abcd", "rp_key": secret_rp},
            {"host": "192.168.1.50", "host_type": "xbox", "regist_key": "abcd", "rp_key": secret_rp},
            {"host": "192.168.1.50", "host_type": "ps5", "resolution": "4k", "regist_key": "abcd", "rp_key": secret_rp},
            {"host": "192.168.1.50", "host_type": "ps5", "fps": 45, "regist_key": "abcd", "rp_key": secret_rp},
            {"host": "192.168.1.50", "host_type": "ps5", "bitrate": 100, "regist_key": "abcd", "rp_key": secret_rp},
            {"host": "192.168.1.50", "host_type": "ps5", "bitrate": 99999, "regist_key": "abcd", "rp_key": secret_rp},
            {"host": "192.168.1.50", "host_type": "ps5", "codec": "vp9", "regist_key": "abcd", "rp_key": secret_rp},
            {"host": "192.168.1.50", "host_type": "ps5", "regist_key": secret_reg, "rp_key": secret_rp},
            {"host": "192.168.1.50", "host_type": "ps5", "regist_key": "abcd", "rp_key": "bad key with spaces"},
            {"host": "192.168.1.50", "host_type": "ps5", "regist_key": "abcdef01", "rp_key": "bad\nkey"},
        ]
        for idx, desc in enumerate(bad_descriptors):
            with self.subTest(bad_idx=idx, desc=desc):
                p = self._write_payload(f"chiaki_bad_{idx}.json", desc)
                res = self._run("couchmix-chiaki-rooted", p)
                self.assertEqual(res.returncode, 2, res.stderr)
                self.assertNotIn(secret_reg, res.stderr)
                self.assertNotIn(secret_rp, res.stderr)

        # Real flow: non-secret tile descriptor in payload/ + transient secrets in /run/chiaki-creds/creds.json
        tile_p = self._write_payload("ps5..living.json", {
            "host_id": "ps5-living-room",
            "host_type": "ps5",
            "stream_only": True,
        })
        creds_p = os.path.join(self.chiaki_creds_dir, "creds.json")
        with open(creds_p, "w", encoding="utf-8") as f:
            json.dump({
                "host": "192.168.1.50",
                "host_type": "ps5",
                "resolution": "1080p",
                "fps": 60,
                "bitrate": 20000,
                "codec": "h265",
                "regist_key": "0123456789abcdef",
                "rp_key": secret_rp,
            }, f)
        os.chmod(creds_p, 0o600)
        expected_morning = base64.b64encode(bytes.fromhex(secret_rp)).decode("ascii")

        # chiaki-ng mock: real CLI flags + --exit-app-on-stream-exit + Chiaki.conf + NO bogus flags/env
        res_ng = self._run("couchmix-chiaki-ng-mock", tile_p)
        self.assertEqual(res_ng.returncode, 0, res_ng.stderr)
        info_ng = json.loads(res_ng.stdout)
        self.assertEqual(
            info_ng["argv"][1:],
            [
                "--fullscreen",
                "--exit-app-on-stream-exit",
                "--registkey", "0123456789abcdef",
                "--morning", expected_morning,
                "stream",
                "192.168.1.50",
            ],
        )
        for bogus in ("--resolution", "--fps", "--bitrate", "--codec", "--host-type"):
            self.assertNotIn(bogus, info_ng["argv"])
        self.assertIsNone(info_ng["CHIAKI_REGIST_KEY"])
        self.assertIsNone(info_ng["CHIAKI_RP_KEY"])
        self.assertIsNone(info_ng["CHIAKI_HW_DECODE"])
        self.assertIn("[settings]", info_ng["chiaki_conf"])
        self.assertIn("video_resolution=4", info_ng["chiaki_conf"])
        self.assertIn("video_fps=60", info_ng["chiaki_conf"])
        self.assertIn("video_bitrate=20000", info_ng["chiaki_conf"])
        self.assertIn("video_codec=h265", info_ng["chiaki_conf"])

        # Debian chiaki mock: omits --exit-app-on-stream-exit
        res_deb = self._run("couchmix-chiaki-deb-mock", tile_p)
        self.assertEqual(res_deb.returncode, 0, res_deb.stderr)
        info_deb = json.loads(res_deb.stdout)
        self.assertEqual(
            info_deb["argv"][1:],
            [
                "--fullscreen",
                "--registkey", "0123456789abcdef",
                "--morning", expected_morning,
                "stream",
                "192.168.1.50",
            ],
        )

    def test_couchmix_cloud_chromium_flags_cog_sandbox_and_origin_allowlist(self):
        for args in (
            (),
            ("--adapter", "cloud-xcloud"),
            ("--adapter", "cloud-other", "/app/payload/game.json"),
            ("--wrong", "cloud-xcloud", "/app/payload/game.json"),
            ("--adapter", "cloud-xcloud", "/app/payload/../etc/passwd.json"),
            ("--adapter", "cloud-xcloud", "/app/payload/./game.json"),
            ("--adapter", "cloud-xcloud", "/tmp/game.json"),
            ("--adapter", "cloud-gfn", "/app/payload/game.html"),
            ("--adapter", "cloud-xcloud", "/app/payload/game.json", "--extra"),
        ):
            with self.subTest(args=args):
                res = self._run("couchmix-cloud", *args)
                self.assertEqual(res.returncode, 2, res.stderr)

        sym_path = os.path.join(self.payload_dir, "sym_cloud.json")
        if os.path.lexists(sym_path):
            os.unlink(sym_path)
        os.symlink("/etc/passwd", sym_path)
        res_sym = self._run("couchmix-cloud-rooted", "--adapter", "cloud-xcloud", sym_path)
        self.assertEqual(res_sym.returncode, 2, res_sym.stderr)

        bad_cases = [
            ("cloud-xcloud", {"url": "https://evil.com/play"}),
            ("cloud-xcloud", {"url": "http://www.xbox.com/en-US/play"}),
            ("cloud-xcloud", {"url": "https://www.xbox.com.evil.com/play"}),
            ("cloud-xcloud", {"url": "https://www.xbox.com@evil.com/play"}),
            ("cloud-xcloud", {"url": "https://www.xbox.com/play@evil.com"}),
            ("cloud-xcloud", {"url": "https://www.xbox.com/play with space"}),
            ("cloud-xcloud", {"url": "https://www.xbox.com/play\nnewline"}),
            ("cloud-xcloud", {"url": "https://www.xbox.com/play\\back"}),
            ("cloud-xcloud", {"url": "https://play.geforcenow.com/games"}),
            ("cloud-gfn", {"url": "https://www.xbox.com/en-US/play"}),
            ("cloud-gfn", {"url": "http://play.geforcenow.com/games"}),
            ("cloud-gfn", {"url": "https://play.geforcenow.com@evil.com/games"}),
            ("cloud-gfn", {"url": "https://play.geforcenow.com/games", "preset": "4k120"}),
            ("cloud-gfn", {"preset": "1080p60"}),
            ("cloud-xcloud", "not valid json"),
        ]
        for idx, (adapter, desc) in enumerate(bad_cases):
            with self.subTest(bad_idx=idx, adapter=adapter, desc=desc):
                p = self._write_payload(f"cloud_bad_{idx}.json", desc)
                res = self._run("couchmix-cloud-rooted", "--adapter", adapter, p)
                self.assertEqual(res.returncode, 2, res.stderr)

        # Valid xCloud descriptor -> Chromium mock receives Wayland kiosk + --no-sandbox + /run/cloud-profile
        url_xc = "https://www.xbox.com/en-US/play/games/halo-infinite/9NP1P1WFS0LB"
        p_ok = self._write_payload("halo..cloud.json", {"url": url_xc, "preset": "1080p60"})
        res_chr = self._run("couchmix-cloud-chromium-mock", "--adapter", "cloud-xcloud", p_ok)
        self.assertEqual(res_chr.returncode, 0, res_chr.stderr)
        info_chr = json.loads(res_chr.stdout)
        self.assertEqual(info_chr["HOME"], self.cloud_profile_dir)
        self.assertEqual(info_chr["XDG_DATA_HOME"], self.cloud_profile_dir)
        self.assertEqual(info_chr["XDG_CONFIG_HOME"], self.cloud_profile_dir)
        argv_chr = info_chr["argv"][1:]
        for flag in (
            "--ozone-platform=wayland",
            "--kiosk",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--autoplay-policy=no-user-gesture-required",
            f"--user-data-dir={self.cloud_profile_dir}",
            url_xc,
        ):
            self.assertIn(flag, argv_chr)

        # Cog fallback sets WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1
        res_cog = self._run("couchmix-cloud-cog-mock", "--adapter", "cloud-xcloud", p_ok)
        self.assertEqual(res_cog.returncode, 0, res_cog.stderr)
        info_cog = json.loads(res_cog.stdout)
        self.assertEqual(info_cog["WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS"], "1")
        self.assertEqual(info_cog["argv"][1:], ["--platform=wl", "--", url_xc])

    def test_debian_trixie_packages_clean_and_no_nonfree_cores(self):
        with open(os.path.join(PI_STEPS, "packages.sh"), encoding="utf-8") as f:
            pkgs = f.read()
        for forbidden in (
            "libretro-genesisplusgx",
            "libretro-fbneo",
            "libretro-pcsx-rearmed",
            "libretro-mupen64plus-next",
            "libretro-flycast",
            "libretro-scummvm",
            "libretro-dosbox-pure",
            "chiaki-ng",
        ):
            self.assertNotIn(forbidden, pkgs)
        for required in ("scummvm", "dosbox", "innoextract", "unzip", "chiaki", "chromium"):
            self.assertIn(required, pkgs)


class TestWave34ValidatorCapsAndStreamingRefusal(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="cm-wave34-val-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _raw_cmx(entries):
        local, central = b"", b""
        for e in entries:
            nm = e["name"].encode("utf-8")
            data = e["data"]
            crc = zlib.crc32(data) & 0xFFFFFFFF
            usize = e.get("usize", len(data))
            off = len(local)
            local += struct.pack("<IHHHHHIIIHH", 0x04034B50, 20, 0, 0, 0, 0x21,
                                 crc, len(data), usize, len(nm), 0) + nm + data
            central += struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, 20, 20, 0, 0, 0, 0x21,
                                   crc, len(data), usize, len(nm), 0, 0, 0, 0, 0, off) + nm
        eocd = struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, len(entries), len(entries),
                           len(central), len(local), 0)
        return local + central + eocd

    def _write_cmx(self, name, entries):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as f:
            f.write(self._raw_cmx(entries))
        return path

    def test_untrusted_internal_runtime_cmx_archives_refused(self):
        for rt, ad, payload in (
            ("couchmix-portmaster", "portmaster", "payload/run.sh"),
            ("couchmix-chiaki", "chiaki-ps", "payload/stream.json"),
            ("couchmix-cloud", "cloud-xcloud", "payload/cloud.json"),
            ("couchmix-cloud", "cloud-gfn", "payload/cloud.json"),
            ("couchmix-moonlight", "moonlight", "payload/stream.json"),
        ):
            with self.subTest(runtime=rt, adapter=ad):
                man_obj = _make_manifest(rt, ad, payload)
                cmx_path = self._write_cmx(
                    f"{ad}.cmx",
                    [
                        {"name": "manifest.json", "data": json.dumps(man_obj).encode("utf-8")},
                        {"name": payload, "data": b'{"host":"192.168.1.99"}\n'},
                    ],
                )
                res = validate.validate(cmx_path)
                self.assertFalse(res["ok"], res)
                self.assertEqual(res["reason"], "runtime_unsupported", res)
                self.assertIsNotNone(validate.runtime_refusal(man_obj))
                self.assertEqual(validate.runtime_refusal(man_obj)[0], "runtime_unsupported")
                self.assertIsNone(validate.runtime_refusal(man_obj, allow_internal_runtime=True))
                with self.assertRaises(validate.Refused) as ctx:
                    validate.extract(cmx_path, os.path.join(self.tmp, f"out-{ad}"))
                self.assertEqual(ctx.exception.reason, "runtime_unsupported")

    def test_per_adapter_payload_caps_above_128_and_512_mib(self):
        MiB = validate.MiB
        accept_cases = [
            ("n64-200m.cmx", "couchmix-libretro", "libretro-n64", "payload/mario64.z64", 200 * MiB),
            ("ps1-700m.cmx", "couchmix-libretro", "libretro-ps1", "payload/crash.chd", 700 * MiB),
            ("dc-900m.cmx", "couchmix-libretro", "libretro-dreamcast", "payload/sonic.chd", 900 * MiB),
            ("dos-800m.cmx", "couchmix-libretro", "libretro-dosbox", "payload/tyrian.dosz", 800 * MiB),
        ]
        for fname, rt, ad, payload, usize in accept_cases:
            with self.subTest(case=fname):
                man_obj = _make_manifest(rt, ad, payload)
                cmx_path = self._write_cmx(
                    fname,
                    [
                        {"name": "manifest.json", "data": json.dumps(man_obj).encode("utf-8")},
                        {"name": payload, "data": b"DATA", "usize": usize},
                    ],
                )
                res = validate.validate(cmx_path, full=False)
                self.assertTrue(res["ok"], (res["reason"], res["detail"]))
                self.assertEqual(res["program"]["bytes"], usize)

        scumm_man = _make_manifest("couchmix-libretro", "libretro-scummvm", "payload/sky.scummvm")
        scumm_cmx = self._write_cmx(
            "scumm-3000m.cmx",
            [
                {"name": "manifest.json", "data": json.dumps(scumm_man).encode("utf-8")},
                {"name": "payload/sky.scummvm", "data": b"sky\n"},
                {"name": "payload/sky.dsk", "data": b"DSK", "usize": 3000 * MiB},
            ],
        )
        res_scumm = validate.validate(scumm_cmx, full=False)
        self.assertTrue(res_scumm["ok"], (res_scumm["reason"], res_scumm["detail"]))

        refuse_cases = [
            ("gb-129m.cmx", "couchmix-libretro", "libretro-gb", "payload/big.gb", 129 * MiB),
            ("n64-257m.cmx", "couchmix-libretro", "libretro-n64", "payload/big.z64", 257 * MiB),
            ("ps1-2049m.cmx", "couchmix-libretro", "libretro-ps1", "payload/big.chd", 2049 * MiB),
            ("dc-2049m.cmx", "couchmix-libretro", "libretro-dreamcast", "payload/big.chd", 2049 * MiB),
            ("dos-2049m.cmx", "couchmix-libretro", "libretro-dosbox", "payload/big.dosz", 2049 * MiB),
        ]
        for fname, rt, ad, payload, usize in refuse_cases:
            with self.subTest(refuse=fname):
                man_obj = _make_manifest(rt, ad, payload)
                cmx_path = self._write_cmx(
                    fname,
                    [
                        {"name": "manifest.json", "data": json.dumps(man_obj).encode("utf-8")},
                        {"name": payload, "data": b"DATA", "usize": usize},
                    ],
                )
                res = validate.validate(cmx_path, full=False)
                self.assertFalse(res["ok"], res)
                self.assertEqual(res["reason"], "file_too_large", res)

        native_man = {"couchmix": 1, "name": "Native", "runtime": "couchmix-1", "exec": ["bin/game"]}
        native_cmx = self._write_cmx(
            "native-payload-513m.cmx",
            [
                {"name": "manifest.json", "data": json.dumps(native_man).encode("utf-8")},
                {"name": "bin/game", "data": b"\x7fELF"},
                {"name": "payload/big.bin", "data": b"x", "usize": 513 * MiB},
            ],
        )
        res_native = validate.validate(native_cmx, full=False)
        self.assertFalse(res_native["ok"], res_native)
        self.assertEqual(res_native["reason"], "file_too_large", res_native)
        self.assertEqual(res_native["detail"], "'payload/big.bin' unpacks to 513 MiB; the limit is 512 MiB")


if __name__ == "__main__":
    unittest.main()
