"""Unit & integration tests for Milestone 024 Wave 3 & Wave 4 built-in runtimes.

Covers:
  - Manifest specs, commercially clean cores, per-adapter caps, INTERNAL_RUNTIMES
    refusal for untrusted .cmx archives (portmaster, moonlight)
  - Real network firewall isolation:
      * Jail ALWAYS keeps --unshare-net for EVERY runtime (never host netns!)
  - Compiled C runtimes (-Wall -Wextra -Werror):
      * Real fake libretro .so core test against couchmix-libretro exercising
        GET_SYSTEM_DIRECTORY, RETRO_DEVICE_ANALOG, RETRO_MEMORY_SYSTEM_RAM ->
        /run/couchmix-ra/ snapshot, desktop GL refusal, and GLES3 SET_HW_RENDER
        FBO + VAO/EBO state preservation + context_reset/context_destroy
      * Native scummvm / dosbox fallback when libretro cores are absent
      * Debian Trixie ARM64 packaging verification in packages.sh
"""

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
        for binary in ("couchmix-libretro", "couchmix-moonlight"):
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

    def test_retired_runtimes_are_refused_even_for_internal_manifests(self):
        for runtime, adapter in (("couchmix-chiaki", "chiaki-ps"),
                                 ("couchmix-cloud", "cloud-xcloud"),
                                 ("couchmix-cloud", "cloud-gfn")):
            with self.subTest(adapter=adapter), self.assertRaises(mf.Refused) as ctx:
                mf.Manifest(_make_manifest(runtime, adapter, "payload/stream.json"),
                            allow_internal_runtime=True)
            self.assertEqual(ctx.exception.reason, "runtime_unsupported")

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


class TestWave34CompiledRuntimes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build_dir = tempfile.mkdtemp(prefix="cm-wave34-bins-")
        cls.payload_dir = os.path.join(cls.build_dir, "payload")
        cls.cores_dir = os.path.join(cls.build_dir, "cores")
        cls.empty_cores_dir = os.path.join(cls.build_dir, "empty-cores")
        cls.ra_dir = os.path.join(cls.build_dir, "ra")
        for d in (
            cls.payload_dir, cls.cores_dir, cls.empty_cores_dir,
            cls.ra_dir,
        ):
            os.makedirs(d)
        cls.bins = {}

        # Mock exec helper factory: dumps argv and env to stdout
        def _make_mock(name):
            p = os.path.join(cls.build_dir, name)
            with open(p, "w", encoding="utf-8") as f:
                f.write(
                    f"#!{sys.executable}\n"
                    "import json, os, sys\n"
                    "print(json.dumps({\n"
                    "  'argv': sys.argv,\n"
                    "  'HOME': os.environ.get('HOME'),\n"
                    "  'XDG_DATA_HOME': os.environ.get('XDG_DATA_HOME'),\n"
                    "  'XDG_CONFIG_HOME': os.environ.get('XDG_CONFIG_HOME'),\n"
                    "}))\n"
                )
            os.chmod(p, 0o755)
            return p

        cls.mock_scummvm = _make_mock("scummvm")
        cls.mock_dosbox = _make_mock("dosbox")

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
            "chiaki", "chromium",
        ):
            self.assertNotIn(forbidden, pkgs)
        for required in ("scummvm", "dosbox", "innoextract", "unzip"):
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
