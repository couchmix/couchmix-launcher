/*
 * couchmix-libretro: thin Couchmix-owned libretro host
 * (docs/MILESTONE_022.md, docs/MILESTONE_023.md, docs/MILESTONE_024.md).
 *
 * Loads one strictly allowlisted open-source libretro core by --adapter name,
 * renders aspect-preserving frames via SDL2 (software/SDL_Renderer for 2D
 * cores or OpenGL ES 3 / GL FBO for RETRO_ENVIRONMENT_SET_HW_RENDER 3D cores)
 * so couchmix-shim.so observes every frame, handles cooperative pause, and
 * fades PulseAudio cleanly. Maps 1-4 SDL_GameController pads from
 * /dev/couchmix-pads to RETRO_DEVICE_JOYPAD and RETRO_DEVICE_ANALOG, persists
 * SRAM atomically into /save/sram.bin, and optionally snapshots
 * RETRO_MEMORY_SYSTEM_RAM atomically to --ra-ram-out under /save/ or /run/.
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include <SDL.h>
#ifdef HAVE_GLES2
#include <GLES2/gl2.h>
#ifndef GL_DEPTH24_STENCIL8_OES
#define GL_DEPTH24_STENCIL8_OES 0x88F0
#endif
#endif

#include "libretro_abi.h"

#define RA_RAM_MAX_BYTES (16u * 1024u * 1024u)

struct core_api {
    void *handle;
    void (*init)(void);
    void (*deinit)(void);
    unsigned (*api_version)(void);
    void (*get_system_info)(struct retro_system_info *info);
    void (*get_system_av_info)(struct retro_system_av_info *info);
    void (*set_environment)(retro_environment_t);
    void (*set_video_refresh)(retro_video_refresh_t);
    void (*set_audio_sample)(retro_audio_sample_t);
    void (*set_audio_sample_batch)(retro_audio_sample_batch_t);
    void (*set_input_poll)(retro_input_poll_t);
    void (*set_input_state)(retro_input_state_t);
    bool (*load_game)(const struct retro_game_info *game);
    void (*unload_game)(void);
    void (*run)(void);
    void *(*get_memory_data)(unsigned id);
    size_t (*get_memory_size)(unsigned id);
};

/* Allowlisted adapters -> open-source cores only (no non-commercial cores). */
struct adapter_map {
    const char *adapter;
    const char *cores[4];
};

static const struct adapter_map ADAPTERS[] = {
    {"libretro-gb",        {"sameboy_libretro.so", "gambatte_libretro.so", "mgba_libretro.so", NULL}},
    {"libretro-gbc",       {"sameboy_libretro.so", "gambatte_libretro.so", "mgba_libretro.so", NULL}},
    {"libretro-gba",       {"mgba_libretro.so", NULL, NULL, NULL}},
    {"libretro-nes",       {"nestopia_libretro.so", NULL, NULL, NULL}},
    {"libretro-snes",      {"bsnes_mercury_performance_libretro.so", "bsnes_mercury_balanced_libretro.so", NULL, NULL}},
    {"libretro-genesis",   {"genesis_plus_gx_libretro.so", "picodrive_libretro.so", NULL, NULL}},
    {"libretro-arcade",    {"fbneo_libretro.so", NULL, NULL, NULL}},
    {"libretro-ps1",       {"swanstation_libretro.so", "pcsx_rearmed_libretro.so", NULL, NULL}},
    {"libretro-n64",       {"mupen64plus_next_libretro.so", "parallel_n64_libretro.so", NULL, NULL}},
    {"libretro-dreamcast", {"flycast_libretro.so", NULL, NULL, NULL}},
    {"libretro-scummvm",   {"scummvm_libretro.so", NULL, NULL, NULL}},
    {"libretro-dosbox",    {"dosbox_pure_libretro.so", NULL, NULL, NULL}},
    {NULL, {NULL}}
};

#ifndef COUCHMIX_CORE_DIR
#define COUCHMIX_CORE_DIR "/usr/lib/couchmix/runtimes/cores"
#endif

static const char *CORE_DIRS[] = {
    COUCHMIX_CORE_DIR,
    "/usr/lib/aarch64-linux-gnu/libretro",
    "/usr/lib/x86_64-linux-gnu/libretro",
    "/usr/lib/libretro",
    NULL
};

/* ── Global host state ── */
static volatile sig_atomic_t g_quit = 0;
static SDL_Window *g_win = NULL;
static SDL_Renderer *g_ren = NULL;
static SDL_Texture *g_tex = NULL;
static SDL_AudioDeviceID g_audio = 0;
static SDL_GameController *g_pads[4] = {NULL, NULL, NULL, NULL};

static unsigned g_pixel_format = RETRO_PIXEL_FORMAT_0RGB1555;
static unsigned g_tex_w = 0, g_tex_h = 0;
static uint32_t *g_conv_buf = NULL;
static size_t g_conv_cap = 0;
static float g_aspect = 4.0f / 3.0f;
static uint32_t g_sram_hash = 0;
static uint32_t g_ra_ram_hash = 0;
static bool g_ra_ram_written = false;

#ifdef HAVE_GLES2
static SDL_GLContext g_gl_ctx = NULL;
static struct retro_hw_render_callback g_hw_cb;
static bool g_hw_requested = false;
static bool g_hw_active = false;
static GLuint g_hw_fbo = 0;
static GLuint g_hw_tex = 0;
static GLuint g_hw_rbo = 0;
static GLuint g_hw_prog = 0;
static GLint g_hw_u_tex = -1;
static unsigned g_hw_fbo_w = 0;
static unsigned g_hw_fbo_h = 0;

static uintptr_t hw_get_current_framebuffer(void) {
    return (uintptr_t)g_hw_fbo;
}

static retro_proc_address_t hw_get_proc_address(const char *sym) {
    void *p = SDL_GL_GetProcAddress(sym);
    retro_proc_address_t fn = NULL;
    memcpy(&fn, &p, sizeof(fn));
    return fn;
}

static GLuint hw_compile_shader(GLenum type, const char *src) {
    GLuint s = glCreateShader(type);
    if (!s) return 0;
    glShaderSource(s, 1, &src, NULL);
    glCompileShader(s);
    GLint ok = 0;
    glGetShaderiv(s, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        glDeleteShader(s);
        return 0;
    }
    return s;
}

static GLuint hw_make_blit_program(void) {
    static const char *VS =
        "attribute vec2 a_pos;"
        "attribute vec2 a_uv;"
        "varying vec2 v_uv;"
        "void main() { v_uv = a_uv; gl_Position = vec4(a_pos, 0.0, 1.0); }";
    static const char *FS =
        "precision mediump float;"
        "uniform sampler2D u_tex;"
        "varying vec2 v_uv;"
        "void main() { gl_FragColor = vec4(texture2D(u_tex, v_uv).rgb, 1.0); }";
    GLuint v = hw_compile_shader(GL_VERTEX_SHADER, VS);
    GLuint f = hw_compile_shader(GL_FRAGMENT_SHADER, FS);
    if (!v || !f) {
        if (v) glDeleteShader(v);
        if (f) glDeleteShader(f);
        return 0;
    }
    GLuint p = glCreateProgram();
    glAttachShader(p, v);
    glAttachShader(p, f);
    glBindAttribLocation(p, 0, "a_pos");
    glBindAttribLocation(p, 1, "a_uv");
    glLinkProgram(p);
    glDeleteShader(v);
    glDeleteShader(f);
    GLint ok = 0;
    glGetProgramiv(p, GL_LINK_STATUS, &ok);
    if (!ok) {
        glDeleteProgram(p);
        return 0;
    }
    g_hw_u_tex = glGetUniformLocation(p, "u_tex");
    return p;
}

static bool hw_init_fbo(unsigned w, unsigned h, bool depth, bool stencil) {
    if (w == 0) w = 640;
    if (h == 0) h = 480;
    if (w > 4096) w = 4096;
    if (h > 4096) h = 4096;

    glGenTextures(1, &g_hw_tex);
    glBindTexture(GL_TEXTURE_2D, g_hw_tex);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, (GLsizei)w, (GLsizei)h, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);

    glGenFramebuffers(1, &g_hw_fbo);
    glBindFramebuffer(GL_FRAMEBUFFER, g_hw_fbo);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, g_hw_tex, 0);

    if (depth || stencil) {
        glGenRenderbuffers(1, &g_hw_rbo);
        glBindRenderbuffer(GL_RENDERBUFFER, g_hw_rbo);
        if (depth && stencil) {
            glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH24_STENCIL8_OES, (GLsizei)w, (GLsizei)h);
            glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_RENDERBUFFER, g_hw_rbo);
            glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_STENCIL_ATTACHMENT, GL_RENDERBUFFER, g_hw_rbo);
            if (glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) {
                glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_STENCIL_ATTACHMENT, GL_RENDERBUFFER, 0);
                glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH_COMPONENT16, (GLsizei)w, (GLsizei)h);
                glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_RENDERBUFFER, g_hw_rbo);
            }
        } else if (depth) {
            glRenderbufferStorage(GL_RENDERBUFFER, GL_DEPTH_COMPONENT16, (GLsizei)w, (GLsizei)h);
            glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_DEPTH_ATTACHMENT, GL_RENDERBUFFER, g_hw_rbo);
        } else {
            glRenderbufferStorage(GL_RENDERBUFFER, GL_STENCIL_INDEX8, (GLsizei)w, (GLsizei)h);
            glFramebufferRenderbuffer(GL_FRAMEBUFFER, GL_STENCIL_ATTACHMENT, GL_RENDERBUFFER, g_hw_rbo);
        }
    }

    GLenum status = glCheckFramebufferStatus(GL_FRAMEBUFFER);
    glBindFramebuffer(GL_FRAMEBUFFER, 0);
    if (status != GL_FRAMEBUFFER_COMPLETE) {
        return false;
    }
    g_hw_fbo_w = w;
    g_hw_fbo_h = h;
    return true;
}

static void hw_destroy(void) {
    if (g_hw_active && g_hw_cb.context_destroy) {
        g_hw_cb.context_destroy();
    }
    g_hw_active = false;
    if (g_gl_ctx) {
        if (g_hw_prog) { glDeleteProgram(g_hw_prog); g_hw_prog = 0; }
        if (g_hw_fbo)  { glDeleteFramebuffers(1, &g_hw_fbo); g_hw_fbo = 0; }
        if (g_hw_rbo)  { glDeleteRenderbuffers(1, &g_hw_rbo); g_hw_rbo = 0; }
        if (g_hw_tex)  { glDeleteTextures(1, &g_hw_tex); g_hw_tex = 0; }
        SDL_GL_DeleteContext(g_gl_ctx);
        g_gl_ctx = NULL;
    }
    g_hw_fbo_w = 0;
    g_hw_fbo_h = 0;
    g_hw_u_tex = -1;
}

static bool hw_init(unsigned max_w, unsigned max_h, Uint32 wflags) {
    if (g_hw_cb.context_type == RETRO_HW_CONTEXT_OPENGLES2) {
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_PROFILE_MASK, SDL_GL_CONTEXT_PROFILE_ES);
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_MAJOR_VERSION, 2);
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_MINOR_VERSION, 0);
    } else if (g_hw_cb.context_type == RETRO_HW_CONTEXT_OPENGL ||
               g_hw_cb.context_type == RETRO_HW_CONTEXT_OPENGL_CORE) {
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_PROFILE_MASK, SDL_GL_CONTEXT_PROFILE_ES);
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_MAJOR_VERSION, 3);
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_MINOR_VERSION, 0);
    } else {
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_PROFILE_MASK, SDL_GL_CONTEXT_PROFILE_ES);
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_MAJOR_VERSION, 3);
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_MINOR_VERSION, 0);
    }
    SDL_GL_SetAttribute(SDL_GL_DOUBLEBUFFER, 1);

    g_win = SDL_CreateWindow("Couchmix", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED,
                             1920, 1080, wflags | SDL_WINDOW_OPENGL);
    if (!g_win) return false;
    g_gl_ctx = SDL_GL_CreateContext(g_win);
    if (!g_gl_ctx) {
        /* Fall back to GLES 2.0 context if GLES 3.0 is unavailable. */
        SDL_DestroyWindow(g_win);
        g_win = NULL;
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_PROFILE_MASK, SDL_GL_CONTEXT_PROFILE_ES);
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_MAJOR_VERSION, 2);
        SDL_GL_SetAttribute(SDL_GL_CONTEXT_MINOR_VERSION, 0);
        g_win = SDL_CreateWindow("Couchmix", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED,
                                 1920, 1080, wflags | SDL_WINDOW_OPENGL);
        if (!g_win) return false;
        g_gl_ctx = SDL_GL_CreateContext(g_win);
        if (!g_gl_ctx) return false;
    }
    SDL_GL_SetSwapInterval(1);
    SDL_ShowCursor(SDL_DISABLE);

    g_hw_prog = hw_make_blit_program();
    if (!g_hw_prog || !hw_init_fbo(max_w, max_h, g_hw_cb.depth, g_hw_cb.stencil)) {
        hw_destroy();
        return false;
    }
    g_hw_active = true;
    if (g_hw_cb.context_reset) {
        g_hw_cb.context_reset();
    }
    return true;
}

static void hw_blit_frame(unsigned width, unsigned height) {
    if (!g_gl_ctx || !g_win || !g_hw_tex || !g_hw_prog) return;
    int out_w = 1920, out_h = 1080;
    SDL_GL_GetDrawableSize(g_win, &out_w, &out_h);
    if (out_w <= 0) out_w = 1920;
    if (out_h <= 0) out_h = 1080;

    float aspect = g_aspect > 0.1f ? g_aspect : ((float)width / (float)height);
    int dst_h = out_h;
    int dst_w = (int)(dst_h * aspect + 0.5f);
    if (dst_w > out_w) {
        dst_w = out_w;
        dst_h = (int)(dst_w / aspect + 0.5f);
    }
    int vx = (out_w - dst_w) / 2;
    int vy = (out_h - dst_h) / 2;

    float u_max = (g_hw_fbo_w > 0 && width < g_hw_fbo_w) ? ((float)width / (float)g_hw_fbo_w) : 1.0f;
    float v_max = (g_hw_fbo_h > 0 && height < g_hw_fbo_h) ? ((float)height / (float)g_hw_fbo_h) : 1.0f;
    float v_bot = g_hw_cb.bottom_left_origin ? 0.0f : v_max;
    float v_top = g_hw_cb.bottom_left_origin ? v_max : 0.0f;

    GLfloat pos[8] = {-1.0f, -1.0f, 1.0f, -1.0f, -1.0f, 1.0f, 1.0f, 1.0f};
    GLfloat uv[8]  = {0.0f, v_bot, u_max, v_bot, 0.0f, v_top, u_max, v_top};

    glBindFramebuffer(GL_FRAMEBUFFER, 0);
    glDisable(GL_SCISSOR_TEST);
    glDisable(GL_DEPTH_TEST);
    glDisable(GL_STENCIL_TEST);
    glDisable(GL_BLEND);
    glDisable(GL_CULL_FACE);
    glColorMask(GL_TRUE, GL_TRUE, GL_TRUE, GL_TRUE);
    glViewport(0, 0, out_w, out_h);
    glClearColor(0.0f, 0.0f, 0.0f, 1.0f);
    glClear(GL_COLOR_BUFFER_BIT);
    glViewport(vx, vy, dst_w, dst_h);

    glUseProgram(g_hw_prog);
    glBindBuffer(GL_ARRAY_BUFFER, 0);
    glBindBuffer(GL_ELEMENT_ARRAY_BUFFER, 0);
    glActiveTexture(GL_TEXTURE0);
    glBindTexture(GL_TEXTURE_2D, g_hw_tex);
    if (g_hw_u_tex >= 0) glUniform1i(g_hw_u_tex, 0);
    glEnableVertexAttribArray(0);
    glEnableVertexAttribArray(1);
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, pos);
    glVertexAttribPointer(1, 2, GL_FLOAT, GL_FALSE, 0, uv);
    glDrawArrays(GL_TRIANGLE_STRIP, 0, 4);
    glDisableVertexAttribArray(0);
    glDisableVertexAttribArray(1);
    glUseProgram(0);
    SDL_GL_SwapWindow(g_win);
}
#endif

static void on_signal(int sig) {
    (void)sig;
    g_quit = 1;
}

static uint32_t fnv1a(const uint8_t *data, size_t n) {
    uint32_t h = 2166136261u;
    for (size_t i = 0; i < n; i++) {
        h ^= data[i];
        h *= 16777619u;
    }
    return h;
}

static bool valid_rel_components(const char *rel) {
    if (!rel || !*rel || rel[0] == '/') return false;
    if (strchr(rel, '\\') != NULL) return false;
    const char *p = rel;
    while (*p) {
        const char *slash = strchr(p, '/');
        size_t len = slash ? (size_t)(slash - p) : strlen(p);
        if (len == 0 || len > 240) return false;
        if ((len == 1 && p[0] == '.') || (len == 2 && p[0] == '.' && p[1] == '.')) return false;
        for (size_t i = 0; i < len; i++) {
            unsigned char ch = (unsigned char)p[i];
            if (ch < 0x20 || ch == 0x7f) return false;
        }
        if (!slash) break;
        p = slash + 1;
    }
    return true;
}

static bool valid_payload_path(const char *p) {
    if (!p || strncmp(p, "/app/payload/", 13) != 0) return false;
    if (strstr(p, "..") != NULL || strchr(p, '\\') != NULL) return false;
    if (strlen(p) <= 13 || strlen(p) >= PATH_MAX) return false;
    return valid_rel_components(p + 13);
}

static bool valid_ra_ram_path(const char *p) {
    if (!p || strlen(p) >= PATH_MAX - 16) return false;
    if (strstr(p, "..") != NULL || strchr(p, '\\') != NULL) return false;
    if (strncmp(p, "/save/", 6) == 0) {
        return valid_rel_components(p + 6);
    }
    if (strncmp(p, "/run/", 5) == 0) {
        return valid_rel_components(p + 5);
    }
    return false;
}

static void snapshot_ra_ram(struct core_api *core, const char *out_path, bool force) {
    if (!out_path || !*out_path || !core->get_memory_data || !core->get_memory_size) return;
    size_t sz = core->get_memory_size(RETRO_MEMORY_SYSTEM_RAM);
    const uint8_t *ptr = (const uint8_t *)core->get_memory_data(RETRO_MEMORY_SYSTEM_RAM);
    if (!ptr || sz == 0) return;
    if (sz > RA_RAM_MAX_BYTES) sz = RA_RAM_MAX_BYTES;

    uint32_t h = fnv1a(ptr, sz);
    if (!force && g_ra_ram_written && h == g_ra_ram_hash) return;

    const char *root = NULL;
    const char *rel = NULL;
    if (strncmp(out_path, "/save/", 6) == 0) {
        root = "/save";
        rel = out_path + 6;
    } else if (strncmp(out_path, "/run/", 5) == 0) {
        root = "/run";
        rel = out_path + 5;
    } else {
        return;
    }

    int dirfd = open(root, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (dirfd < 0) return;

    char copy[PATH_MAX];
    if (snprintf(copy, sizeof(copy), "%s", rel) >= (int)sizeof(copy)) {
        close(dirfd);
        return;
    }

    char *p = copy;
    char *base = copy;
    while (true) {
        char *slash = strchr(p, '/');
        if (!slash) {
            base = p;
            break;
        }
        *slash = '\0';
        int next = openat(dirfd, p, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
        close(dirfd);
        if (next < 0) return;
        dirfd = next;
        p = slash + 1;
    }

    size_t blen = strlen(base);
    if (blen == 0 || blen > 240) {
        close(dirfd);
        return;
    }
    char tmp_name[256];
    memcpy(tmp_name, base, blen);
    memcpy(tmp_name + blen, ".tmp", 5);

    int fd = openat(dirfd, tmp_name, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0644);
    if (fd < 0) {
        close(dirfd);
        return;
    }
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        close(fd);
        unlinkat(dirfd, tmp_name, 0);
        close(dirfd);
        return;
    }

    size_t off = 0;
    bool ok = true;
    while (off < sz) {
        ssize_t w = write(fd, ptr + off, sz - off);
        if (w <= 0) {
            if (w < 0 && errno == EINTR) continue;
            ok = false;
            break;
        }
        off += (size_t)w;
    }
    close(fd);
    if (ok && renameat(dirfd, tmp_name, dirfd, base) == 0) {
        g_ra_ram_hash = h;
        g_ra_ram_written = true;
    } else {
        unlinkat(dirfd, tmp_name, 0);
    }
    close(dirfd);
}

static void save_sram_if_dirty(struct core_api *core, bool force) {
    if (!core->get_memory_data || !core->get_memory_size) return;
    size_t sz = core->get_memory_size(RETRO_MEMORY_SAVE_RAM);
    const uint8_t *ptr = (const uint8_t *)core->get_memory_data(RETRO_MEMORY_SAVE_RAM);
    if (!ptr || sz == 0) return;
    uint32_t h = fnv1a(ptr, sz);
    if (!force && h == g_sram_hash) return;

    const char *save_dir = getenv("COUCHMIX_SAVE_DIR");
    if (!save_dir || !*save_dir) save_dir = "/save";
    char tmp[PATH_MAX], dst[PATH_MAX];
    if (snprintf(tmp, sizeof(tmp), "%s/sram.bin.tmp", save_dir) >= (int)sizeof(tmp)) return;
    if (snprintf(dst, sizeof(dst), "%s/sram.bin", save_dir) >= (int)sizeof(dst)) return;

    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0644);
    if (fd < 0) return;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        close(fd);
        unlink(tmp);
        return;
    }
    size_t off = 0;
    bool ok = true;
    while (off < sz) {
        ssize_t w = write(fd, ptr + off, sz - off);
        if (w <= 0) {
            if (w < 0 && errno == EINTR) continue;
            ok = false;
            break;
        }
        off += (size_t)w;
    }
    if (ok && fsync(fd) != 0) ok = false;
    close(fd);
    if (ok && rename(tmp, dst) == 0) {
        g_sram_hash = h;
    } else {
        unlink(tmp);
    }
}

static void load_sram(struct core_api *core) {
    if (!core->get_memory_data || !core->get_memory_size) return;
    size_t sz = core->get_memory_size(RETRO_MEMORY_SAVE_RAM);
    uint8_t *ptr = (uint8_t *)core->get_memory_data(RETRO_MEMORY_SAVE_RAM);
    if (!ptr || sz == 0) return;

    const char *save_dir = getenv("COUCHMIX_SAVE_DIR");
    if (!save_dir || !*save_dir) save_dir = "/save";
    char dst[PATH_MAX];
    if (snprintf(dst, sizeof(dst), "%s/sram.bin", save_dir) >= (int)sizeof(dst)) return;

    int fd = open(dst, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) {
        g_sram_hash = fnv1a(ptr, sz);
        return;
    }
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
        close(fd);
        g_sram_hash = fnv1a(ptr, sz);
        return;
    }
    size_t off = 0;
    while (off < sz) {
        ssize_t r = read(fd, ptr + off, sz - off);
        if (r <= 0) {
            if (r < 0 && errno == EINTR) continue;
            break;
        }
        off += (size_t)r;
    }
    close(fd);
    g_sram_hash = fnv1a(ptr, sz);
}

/* ── libretro callbacks ── */
static bool cb_env(unsigned cmd, void *data) {
    switch (cmd) {
    case RETRO_ENVIRONMENT_SET_PIXEL_FORMAT:
        if (!data) return false;
        g_pixel_format = *(unsigned *)data;
        return g_pixel_format <= RETRO_PIXEL_FORMAT_RGB565;
    case RETRO_ENVIRONMENT_GET_SYSTEM_DIRECTORY:
        *(const char **)data = "/tmp";
        return true;
    case RETRO_ENVIRONMENT_GET_SAVE_DIRECTORY:
        *(const char **)data = "/save";
        return true;
    case RETRO_ENVIRONMENT_GET_CAN_DUPE:
        *(bool *)data = true;
        return true;
    case RETRO_ENVIRONMENT_GET_VARIABLE:
        if (data) ((struct retro_variable *)data)->value = NULL;
        return false;
    case RETRO_ENVIRONMENT_GET_VARIABLE_UPDATE:
        if (data) *(bool *)data = false;
        return true;
    case RETRO_ENVIRONMENT_SET_SUPPORT_NO_GAME:
        return true;
    case RETRO_ENVIRONMENT_SET_GEOMETRY:
        if (data) {
            const struct retro_game_geometry *geo = (const struct retro_game_geometry *)data;
            if (geo->aspect_ratio > 0.1f) g_aspect = geo->aspect_ratio;
            else if (geo->base_height > 0) g_aspect = (float)geo->base_width / (float)geo->base_height;
        }
        return true;
#ifdef HAVE_GLES2
    case RETRO_ENVIRONMENT_GET_PREFERRED_HW_RENDER:
        if (data) {
            *(unsigned *)data = RETRO_HW_CONTEXT_OPENGLES3;
            return true;
        }
        return false;
    case RETRO_ENVIRONMENT_SET_HW_RENDER:
        if (!data) return false;
        {
            struct retro_hw_render_callback *cb = (struct retro_hw_render_callback *)data;
            if (cb->context_type != RETRO_HW_CONTEXT_OPENGLES3 &&
                cb->context_type != RETRO_HW_CONTEXT_OPENGLES2 &&
                cb->context_type != RETRO_HW_CONTEXT_OPENGL &&
                cb->context_type != RETRO_HW_CONTEXT_OPENGL_CORE) {
                return false;
            }
            cb->get_current_framebuffer = hw_get_current_framebuffer;
            cb->get_proc_address = hw_get_proc_address;
            g_hw_cb = *cb;
            g_hw_requested = true;
            return true;
        }
#endif
    default:
        return false;
    }
}

static void cb_video(const void *data, unsigned width, unsigned height, size_t pitch) {
    if (width == 0 || height == 0) return;
#ifdef HAVE_GLES2
    if (g_hw_active) {
        if (data == RETRO_HW_FRAME_BUFFER_VALID || data == NULL) {
            hw_blit_frame(width, height);
        }
        return;
    }
#endif
    if (!g_ren) return;
    if (!g_tex || g_tex_w != width || g_tex_h != height) {
        if (g_tex) SDL_DestroyTexture(g_tex);
        g_tex = SDL_CreateTexture(g_ren, SDL_PIXELFORMAT_ARGB8888, SDL_TEXTUREACCESS_STREAMING, (int)width, (int)height);
        g_tex_w = width;
        g_tex_h = height;
    }
    if (data && data != RETRO_HW_FRAME_BUFFER_VALID && g_tex) {
        size_t pixels = (size_t)width * (size_t)height;
        if (pixels > g_conv_cap) {
            uint32_t *nb = (uint32_t *)realloc(g_conv_buf, pixels * sizeof(uint32_t));
            if (!nb) return;
            g_conv_buf = nb;
            g_conv_cap = pixels;
        }
        for (unsigned y = 0; y < height; y++) {
            uint32_t *dst = g_conv_buf + (size_t)y * width;
            if (g_pixel_format == RETRO_PIXEL_FORMAT_XRGB8888) {
                const uint32_t *src = (const uint32_t *)((const uint8_t *)data + y * pitch);
                for (unsigned x = 0; x < width; x++) dst[x] = 0xFF000000u | src[x];
            } else if (g_pixel_format == RETRO_PIXEL_FORMAT_RGB565) {
                const uint16_t *src = (const uint16_t *)((const uint8_t *)data + y * pitch);
                for (unsigned x = 0; x < width; x++) {
                    uint16_t c = src[x];
                    uint32_t r = ((c >> 11) & 0x1F) * 255u / 31u;
                    uint32_t g = ((c >> 5) & 0x3F) * 255u / 63u;
                    uint32_t b = (c & 0x1F) * 255u / 31u;
                    dst[x] = 0xFF000000u | (r << 16) | (g << 8) | b;
                }
            } else {
                const uint16_t *src = (const uint16_t *)((const uint8_t *)data + y * pitch);
                for (unsigned x = 0; x < width; x++) {
                    uint16_t c = src[x];
                    uint32_t r = ((c >> 10) & 0x1F) * 255u / 31u;
                    uint32_t g = ((c >> 5) & 0x1F) * 255u / 31u;
                    uint32_t b = (c & 0x1F) * 255u / 31u;
                    dst[x] = 0xFF000000u | (r << 16) | (g << 8) | b;
                }
            }
        }
        SDL_UpdateTexture(g_tex, NULL, g_conv_buf, (int)(width * sizeof(uint32_t)));
    }

    int out_w = 1920, out_h = 1080;
    SDL_GetRendererOutputSize(g_ren, &out_w, &out_h);
    float aspect = g_aspect > 0.1f ? g_aspect : ((float)width / (float)height);
    int dst_h = out_h;
    int dst_w = (int)(dst_h * aspect + 0.5f);
    if (dst_w > out_w) {
        dst_w = out_w;
        dst_h = (int)(dst_w / aspect + 0.5f);
    }
    SDL_Rect dst = {(out_w - dst_w) / 2, (out_h - dst_h) / 2, dst_w, dst_h};
    SDL_SetRenderDrawColor(g_ren, 0, 0, 0, 255);
    SDL_RenderClear(g_ren);
    if (g_tex) SDL_RenderCopy(g_ren, g_tex, NULL, &dst);
    SDL_RenderPresent(g_ren);
}

static size_t cb_audio_batch(const int16_t *data, size_t frames) {
    if (g_audio && data && frames > 0) {
        /* Keep queue bounded (~100 ms) so audio never drifts after pause/resume. */
        if (SDL_GetQueuedAudioSize(g_audio) < 48000u * 4u / 8u) {
            SDL_QueueAudio(g_audio, data, (Uint32)(frames * 2 * sizeof(int16_t)));
        }
    }
    return frames;
}

static void cb_audio_sample(int16_t left, int16_t right) {
    int16_t pair[2] = {left, right};
    cb_audio_batch(pair, 1);
}

static void refresh_pads(void) {
    int n = SDL_NumJoysticks();
    for (int i = 0; i < 4; i++) {
        if (g_pads[i] && !SDL_GameControllerGetAttached(g_pads[i])) {
            SDL_GameControllerClose(g_pads[i]);
            g_pads[i] = NULL;
        }
    }
    for (int i = 0; i < n; i++) {
        if (!SDL_IsGameController(i)) continue;
        SDL_JoystickID jid = SDL_JoystickGetDeviceInstanceID(i);
        bool have = false;
        for (int s = 0; s < 4; s++) {
            if (g_pads[s] && SDL_JoystickInstanceID(SDL_GameControllerGetJoystick(g_pads[s])) == jid) {
                have = true;
                break;
            }
        }
        if (have) continue;
        for (int s = 0; s < 4; s++) {
            if (!g_pads[s]) {
                g_pads[s] = SDL_GameControllerOpen(i);
                break;
            }
        }
    }
}

static void cb_input_poll(void) {
    SDL_Event ev;
    while (SDL_PollEvent(&ev)) {
        if (ev.type == SDL_QUIT) {
            g_quit = 1;
        } else if (ev.type == SDL_CONTROLLERDEVICEADDED || ev.type == SDL_CONTROLLERDEVICEREMOVED) {
            refresh_pads();
        }
    }
}

static int16_t clamp_analog(Sint16 v) {
    return (v == INT16_MIN) ? (int16_t)(-32767) : (int16_t)v;
}

static int16_t cb_input_state(unsigned port, unsigned device, unsigned index, unsigned id) {
    if (port >= 4) return 0;
    SDL_GameController *pad = g_pads[port];

    if (device == RETRO_DEVICE_ANALOG) {
        if (!pad) return 0;
        if (index == RETRO_DEVICE_INDEX_ANALOG_LEFT) {
            if (id == RETRO_DEVICE_ID_ANALOG_X) {
                return clamp_analog(SDL_GameControllerGetAxis(pad, SDL_CONTROLLER_AXIS_LEFTX));
            }
            if (id == RETRO_DEVICE_ID_ANALOG_Y) {
                return clamp_analog(SDL_GameControllerGetAxis(pad, SDL_CONTROLLER_AXIS_LEFTY));
            }
        } else if (index == RETRO_DEVICE_INDEX_ANALOG_RIGHT) {
            if (id == RETRO_DEVICE_ID_ANALOG_X) {
                return clamp_analog(SDL_GameControllerGetAxis(pad, SDL_CONTROLLER_AXIS_RIGHTX));
            }
            if (id == RETRO_DEVICE_ID_ANALOG_Y) {
                return clamp_analog(SDL_GameControllerGetAxis(pad, SDL_CONTROLLER_AXIS_RIGHTY));
            }
        }
        return 0;
    }

    if (device != RETRO_DEVICE_JOYPAD) return 0;
    if (pad) {
        int16_t lx = SDL_GameControllerGetAxis(pad, SDL_CONTROLLER_AXIS_LEFTX);
        int16_t ly = SDL_GameControllerGetAxis(pad, SDL_CONTROLLER_AXIS_LEFTY);
        switch (id) {
        case RETRO_DEVICE_ID_JOYPAD_B:      return SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_A);
        case RETRO_DEVICE_ID_JOYPAD_A:      return SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_B);
        case RETRO_DEVICE_ID_JOYPAD_Y:      return SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_X);
        case RETRO_DEVICE_ID_JOYPAD_X:      return SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_Y);
        case RETRO_DEVICE_ID_JOYPAD_SELECT: return SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_BACK);
        case RETRO_DEVICE_ID_JOYPAD_START:  return SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_START);
        case RETRO_DEVICE_ID_JOYPAD_UP:     return SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_DPAD_UP) || ly < -12000;
        case RETRO_DEVICE_ID_JOYPAD_DOWN:   return SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_DPAD_DOWN) || ly > 12000;
        case RETRO_DEVICE_ID_JOYPAD_LEFT:   return SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_DPAD_LEFT) || lx < -12000;
        case RETRO_DEVICE_ID_JOYPAD_RIGHT:  return SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_DPAD_RIGHT) || lx > 12000;
        case RETRO_DEVICE_ID_JOYPAD_L:      return SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_LEFTSHOULDER);
        case RETRO_DEVICE_ID_JOYPAD_R:      return SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_RIGHTSHOULDER);
        case RETRO_DEVICE_ID_JOYPAD_L2:     return SDL_GameControllerGetAxis(pad, SDL_CONTROLLER_AXIS_TRIGGERLEFT) > 8000;
        case RETRO_DEVICE_ID_JOYPAD_R2:     return SDL_GameControllerGetAxis(pad, SDL_CONTROLLER_AXIS_TRIGGERRIGHT) > 8000;
        case RETRO_DEVICE_ID_JOYPAD_L3:     return SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_LEFTSTICK);
        case RETRO_DEVICE_ID_JOYPAD_R3:     return SDL_GameControllerGetButton(pad, SDL_CONTROLLER_BUTTON_RIGHTSTICK);
        default: return 0;
        }
    }
    /* Keyboard fallback on port 0 for simulator/dev testing. */
    if (port == 0) {
        const Uint8 *k = SDL_GetKeyboardState(NULL);
        switch (id) {
        case RETRO_DEVICE_ID_JOYPAD_UP:     return k[SDL_SCANCODE_UP];
        case RETRO_DEVICE_ID_JOYPAD_DOWN:   return k[SDL_SCANCODE_DOWN];
        case RETRO_DEVICE_ID_JOYPAD_LEFT:   return k[SDL_SCANCODE_LEFT];
        case RETRO_DEVICE_ID_JOYPAD_RIGHT:  return k[SDL_SCANCODE_RIGHT];
        case RETRO_DEVICE_ID_JOYPAD_B:      return k[SDL_SCANCODE_Z];
        case RETRO_DEVICE_ID_JOYPAD_A:      return k[SDL_SCANCODE_X];
        case RETRO_DEVICE_ID_JOYPAD_START:  return k[SDL_SCANCODE_RETURN];
        case RETRO_DEVICE_ID_JOYPAD_SELECT: return k[SDL_SCANCODE_RSHIFT];
        default: return 0;
        }
    }
    return 0;
}

static bool load_core(const char *adapter, struct core_api *out) {
    const struct adapter_map *entry = NULL;
    for (int i = 0; ADAPTERS[i].adapter; i++) {
        if (strcmp(ADAPTERS[i].adapter, adapter) == 0) {
            entry = &ADAPTERS[i];
            break;
        }
    }
    if (!entry) {
        fprintf(stderr, "couchmix-libretro: unknown adapter %s\n", adapter);
        return false;
    }

    void *h = NULL;
    for (int c = 0; entry->cores[c] && !h; c++) {
        for (int d = 0; CORE_DIRS[d] && !h; d++) {
            char path[PATH_MAX];
            if (snprintf(path, sizeof(path), "%s/%s", CORE_DIRS[d], entry->cores[c]) >= (int)sizeof(path))
                continue;
            if (access(path, R_OK) == 0) {
                h = dlopen(path, RTLD_LAZY | RTLD_LOCAL);
            }
        }
    }
    if (!h) {
        fprintf(stderr, "couchmix-libretro: no installed core found for %s\n", adapter);
        return false;
    }

    memset(out, 0, sizeof(*out));
    out->handle = h;
#define LOAD_SYM(field, name) do { \
        out->field = dlsym(h, name); \
        if (!out->field) { \
            fprintf(stderr, "couchmix-libretro: missing symbol %s\n", name); \
            dlclose(h); \
            return false; \
        } \
    } while (0)
    LOAD_SYM(init, "retro_init");
    LOAD_SYM(deinit, "retro_deinit");
    LOAD_SYM(api_version, "retro_api_version");
    LOAD_SYM(get_system_info, "retro_get_system_info");
    LOAD_SYM(get_system_av_info, "retro_get_system_av_info");
    LOAD_SYM(set_environment, "retro_set_environment");
    LOAD_SYM(set_video_refresh, "retro_set_video_refresh");
    LOAD_SYM(set_audio_sample, "retro_set_audio_sample");
    LOAD_SYM(set_audio_sample_batch, "retro_set_audio_sample_batch");
    LOAD_SYM(set_input_poll, "retro_set_input_poll");
    LOAD_SYM(set_input_state, "retro_set_input_state");
    LOAD_SYM(load_game, "retro_load_game");
    LOAD_SYM(unload_game, "retro_unload_game");
    LOAD_SYM(run, "retro_run");
    out->get_memory_data = dlsym(h, "retro_get_memory_data");
    out->get_memory_size = dlsym(h, "retro_get_memory_size");
#undef LOAD_SYM
    return true;
}

int main(int argc, char **argv) {
    const char *adapter = NULL;
    const char *rom_path = NULL;
    const char *ra_ram_out = NULL;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--adapter") == 0) {
            if (adapter || i + 1 >= argc) {
                fprintf(stderr, "usage: couchmix-libretro --adapter <name> [--ra-ram-out <path>] /app/payload/<rom>\n");
                return 2;
            }
            adapter = argv[++i];
        } else if (strcmp(argv[i], "--ra-ram-out") == 0 || strcmp(argv[i], "--ra-mem-out") == 0) {
            if (ra_ram_out || i + 1 >= argc) {
                fprintf(stderr, "usage: couchmix-libretro --adapter <name> [--ra-ram-out <path>] /app/payload/<rom>\n");
                return 2;
            }
            ra_ram_out = argv[++i];
        } else if (argv[i][0] == '-') {
            fprintf(stderr, "couchmix-libretro: unknown argument %s\n", argv[i]);
            return 2;
        } else if (!rom_path) {
            rom_path = argv[i];
        } else {
            fprintf(stderr, "couchmix-libretro: unexpected argument %s\n", argv[i]);
            return 2;
        }
    }

    if (!adapter || !rom_path) {
        fprintf(stderr, "usage: couchmix-libretro --adapter <name> [--ra-ram-out <path>] /app/payload/<rom>\n");
        return 2;
    }
    if (!valid_payload_path(rom_path)) {
        fprintf(stderr, "couchmix-libretro: refused payload path %s\n", rom_path);
        return 2;
    }
    if (ra_ram_out && !valid_ra_ram_path(ra_ram_out)) {
        fprintf(stderr, "couchmix-libretro: refused --ra-ram-out path %s\n", ra_ram_out);
        return 2;
    }

    signal(SIGTERM, on_signal);
    signal(SIGINT, on_signal);

    struct core_api core;
    if (!load_core(adapter, &core)) return 1;

    if (SDL_Init(SDL_INIT_VIDEO | SDL_INIT_AUDIO | SDL_INIT_GAMECONTROLLER) != 0) {
        fprintf(stderr, "couchmix-libretro: SDL_Init failed: %s\n", SDL_GetError());
        dlclose(core.handle);
        return 1;
    }

    Uint32 wflags = SDL_WINDOW_SHOWN;
    if (getenv("COUCHMIX_FULLSCREEN")) wflags |= SDL_WINDOW_FULLSCREEN_DESKTOP;
    refresh_pads();

    core.set_environment(cb_env);
    core.set_video_refresh(cb_video);
    core.set_audio_sample(cb_audio_sample);
    core.set_audio_sample_batch(cb_audio_batch);
    core.set_input_poll(cb_input_poll);
    core.set_input_state(cb_input_state);
    core.init();

    struct retro_system_info sys_info;
    memset(&sys_info, 0, sizeof(sys_info));
    core.get_system_info(&sys_info);

    struct retro_game_info ginfo;
    memset(&ginfo, 0, sizeof(ginfo));
    ginfo.path = rom_path;
    uint8_t *rom_buf = NULL;
    int rom_fd = open(rom_path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (rom_fd < 0) {
        fprintf(stderr, "couchmix-libretro: cannot open %s\n", rom_path);
        goto fail;
    }
    struct stat rom_st;
    if (fstat(rom_fd, &rom_st) != 0 || !S_ISREG(rom_st.st_mode)) {
        fprintf(stderr, "couchmix-libretro: refused non-regular payload %s\n", rom_path);
        close(rom_fd);
        goto fail;
    }
    if (!sys_info.need_fullpath) {
        if (rom_st.st_size <= 0 || rom_st.st_size > (off_t)(256L * 1024 * 1024)) {
            close(rom_fd);
            goto fail;
        }
        size_t sz = (size_t)rom_st.st_size;
        rom_buf = (uint8_t *)malloc(sz);
        if (!rom_buf) {
            close(rom_fd);
            goto fail;
        }
        size_t off = 0;
        while (off < sz) {
            ssize_t r = read(rom_fd, rom_buf + off, sz - off);
            if (r <= 0) {
                if (r < 0 && errno == EINTR) continue;
                close(rom_fd);
                goto fail;
            }
            off += (size_t)r;
        }
        ginfo.data = rom_buf;
        ginfo.size = sz;
    }
    close(rom_fd);

    if (!core.load_game(&ginfo)) {
        fprintf(stderr, "couchmix-libretro: core failed to load %s\n", rom_path);
        goto fail;
    }
    free(rom_buf);
    rom_buf = NULL;

    struct retro_system_av_info av;
    memset(&av, 0, sizeof(av));
    core.get_system_av_info(&av);
    if (av.geometry.aspect_ratio > 0.1f) {
        g_aspect = av.geometry.aspect_ratio;
    } else if (av.geometry.base_height > 0) {
        g_aspect = (float)av.geometry.base_width / (float)av.geometry.base_height;
    }

    bool video_ready = false;
#ifdef HAVE_GLES2
    if (g_hw_requested) {
        unsigned fw = av.geometry.max_width > av.geometry.base_width ? av.geometry.max_width : av.geometry.base_width;
        unsigned fh = av.geometry.max_height > av.geometry.base_height ? av.geometry.max_height : av.geometry.base_height;
        if (!hw_init(fw, fh, wflags)) {
            fprintf(stderr, "couchmix-libretro: GLES HW render init failed: %s\n", SDL_GetError());
            core.unload_game();
            goto fail;
        }
        video_ready = true;
    }
#endif
    if (!video_ready) {
        g_win = SDL_CreateWindow("Couchmix", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED, 1920, 1080, wflags);
        if (!g_win) {
            fprintf(stderr, "couchmix-libretro: SDL_CreateWindow failed: %s\n", SDL_GetError());
            core.unload_game();
            goto fail;
        }
        g_ren = SDL_CreateRenderer(g_win, -1, SDL_RENDERER_ACCELERATED | SDL_RENDERER_PRESENTVSYNC);
        if (!g_ren) g_ren = SDL_CreateRenderer(g_win, -1, SDL_RENDERER_SOFTWARE);
        SDL_ShowCursor(SDL_DISABLE);
    }

    SDL_AudioSpec want;
    memset(&want, 0, sizeof(want));
    want.freq = av.timing.sample_rate > 8000 ? (int)av.timing.sample_rate : 48000;
    want.format = AUDIO_S16SYS;
    want.channels = 2;
    want.samples = 1024;
    g_audio = SDL_OpenAudioDevice(NULL, 0, &want, NULL, 0);
    if (g_audio) SDL_PauseAudioDevice(g_audio, 0);

    load_sram(&core);

    double fps = (av.timing.fps >= 20.0 && av.timing.fps <= 120.0) ? av.timing.fps : 60.0;
    double perf_freq = (double)SDL_GetPerformanceFrequency();
    double frame_ticks = perf_freq / fps;
    double next_frame = (double)SDL_GetPerformanceCounter();
    Uint64 last_save = SDL_GetTicks64();
    Uint64 last_ra = last_save;
    while (!g_quit) {
        core.run();
        next_frame += frame_ticks;
        double now_perf = (double)SDL_GetPerformanceCounter();
        double rem_ms = (next_frame - now_perf) * 1000.0 / perf_freq;
        if (rem_ms > 1.0 && rem_ms < 100.0) {
            SDL_Delay((Uint32)rem_ms);
        } else if (rem_ms < -50.0) {
            /* Resync after cooperative pause or lag spike instead of fast-forwarding. */
            next_frame = now_perf;
        }
        Uint64 now = SDL_GetTicks64();
        if (now - last_save >= 5000) {
            save_sram_if_dirty(&core, false);
            last_save = now;
        }
        if (ra_ram_out && now - last_ra >= 1000) {
            snapshot_ra_ram(&core, ra_ram_out, false);
            last_ra = now;
        }
    }

    save_sram_if_dirty(&core, true);
    if (ra_ram_out) {
        snapshot_ra_ram(&core, ra_ram_out, true);
    }
#ifdef HAVE_GLES2
    hw_destroy();
#endif
    core.unload_game();
    core.deinit();
    if (g_audio) SDL_CloseAudioDevice(g_audio);
    for (int i = 0; i < 4; i++) {
        if (g_pads[i]) SDL_GameControllerClose(g_pads[i]);
    }
    if (g_tex) SDL_DestroyTexture(g_tex);
    if (g_ren) SDL_DestroyRenderer(g_ren);
    if (g_win) SDL_DestroyWindow(g_win);
    free(g_conv_buf);
    SDL_Quit();
    dlclose(core.handle);
    return 0;

fail:
    free(rom_buf);
#ifdef HAVE_GLES2
    hw_destroy();
#endif
    core.deinit();
    for (int i = 0; i < 4; i++) {
        if (g_pads[i]) SDL_GameControllerClose(g_pads[i]);
    }
    if (g_tex) SDL_DestroyTexture(g_tex);
    if (g_ren) SDL_DestroyRenderer(g_ren);
    if (g_win) SDL_DestroyWindow(g_win);
    free(g_conv_buf);
    SDL_Quit();
    dlclose(core.handle);
    return 1;
}
