/*
 * couchmix-libretro: thin Couchmix-owned libretro host (docs/MILESTONE_022.md).
 *
 * Loads one strictly allowlisted open-source libretro core by --adapter name,
 * renders aspect-preserving frames via SDL2 (so couchmix-shim.so observes every
 * frame, handles cooperative pause, and fades PulseAudio cleanly), maps 1-4
 * SDL_GameController pads from /dev/couchmix-pads to RETRO_DEVICE_JOYPAD, and
 * persists SRAM atomically into /save/sram.bin.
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

/* ── Minimal libretro v1 ABI definitions (public domain / MIT libretro.h) ── */
#define RETRO_API_VERSION 1
#define RETRO_DEVICE_JOYPAD 1
#define RETRO_DEVICE_ID_JOYPAD_B      0
#define RETRO_DEVICE_ID_JOYPAD_Y      1
#define RETRO_DEVICE_ID_JOYPAD_SELECT 2
#define RETRO_DEVICE_ID_JOYPAD_START  3
#define RETRO_DEVICE_ID_JOYPAD_UP     4
#define RETRO_DEVICE_ID_JOYPAD_DOWN   5
#define RETRO_DEVICE_ID_JOYPAD_LEFT   6
#define RETRO_DEVICE_ID_JOYPAD_RIGHT  7
#define RETRO_DEVICE_ID_JOYPAD_A      8
#define RETRO_DEVICE_ID_JOYPAD_X      9
#define RETRO_DEVICE_ID_JOYPAD_L     10
#define RETRO_DEVICE_ID_JOYPAD_R     11
#define RETRO_DEVICE_ID_JOYPAD_L2    12
#define RETRO_DEVICE_ID_JOYPAD_R2    13
#define RETRO_DEVICE_ID_JOYPAD_L3    14
#define RETRO_DEVICE_ID_JOYPAD_R3    15

#define RETRO_MEMORY_SAVE_RAM 0

#define RETRO_PIXEL_FORMAT_0RGB1555 0
#define RETRO_PIXEL_FORMAT_XRGB8888 1
#define RETRO_PIXEL_FORMAT_RGB565   2

#define RETRO_ENVIRONMENT_SET_PIXEL_FORMAT   10
#define RETRO_ENVIRONMENT_GET_SYSTEM_DIRECTORY 9
#define RETRO_ENVIRONMENT_GET_SAVE_DIRECTORY 31
#define RETRO_ENVIRONMENT_GET_CAN_DUPE        3
#define RETRO_ENVIRONMENT_GET_VARIABLE       15
#define RETRO_ENVIRONMENT_GET_VARIABLE_UPDATE 17
#define RETRO_ENVIRONMENT_SET_SUPPORT_NO_GAME 18
#define RETRO_ENVIRONMENT_SET_GEOMETRY       37
#define RETRO_ENVIRONMENT_GET_LOG_INTERFACE  27

struct retro_game_geometry {
    unsigned base_width;
    unsigned base_height;
    unsigned max_width;
    unsigned max_height;
    float aspect_ratio;
};

struct retro_system_timing {
    double fps;
    double sample_rate;
};

struct retro_system_av_info {
    struct retro_game_geometry geometry;
    struct retro_system_timing timing;
};

struct retro_game_info {
    const char *path;
    const void *data;
    size_t size;
    const char *meta;
};

struct retro_system_info {
    const char *library_name;
    const char *library_version;
    const char *valid_extensions;
    bool need_fullpath;
    bool block_extract;
};

struct retro_variable {
    const char *key;
    const char *value;
};

typedef bool (*retro_environment_t)(unsigned cmd, void *data);
typedef void (*retro_video_refresh_t)(const void *data, unsigned width, unsigned height, size_t pitch);
typedef void (*retro_audio_sample_t)(int16_t left, int16_t right);
typedef size_t (*retro_audio_sample_batch_t)(const int16_t *data, size_t frames);
typedef void (*retro_input_poll_t)(void);
typedef int16_t (*retro_input_state_t)(unsigned port, unsigned device, unsigned index, unsigned id);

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
    {"libretro-gb",   {"sameboy_libretro.so", "gambatte_libretro.so", "mgba_libretro.so", NULL}},
    {"libretro-gbc",  {"sameboy_libretro.so", "gambatte_libretro.so", "mgba_libretro.so", NULL}},
    {"libretro-gba",  {"mgba_libretro.so", NULL, NULL, NULL}},
    {"libretro-nes",  {"nestopia_libretro.so", NULL, NULL, NULL}},
    {"libretro-snes", {"bsnes_mercury_performance_libretro.so", "bsnes_mercury_balanced_libretro.so", NULL, NULL}},
    {NULL, {NULL}}
};

static const char *CORE_DIRS[] = {
    "/usr/lib/couchmix/runtimes/cores",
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

static bool valid_payload_path(const char *p) {
    if (!p || strncmp(p, "/app/payload/", 13) != 0) return false;
    if (strstr(p, "..") != NULL) return false;
    return strlen(p) > 13 && strlen(p) < PATH_MAX;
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

    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) return;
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

    int fd = open(dst, O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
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
    default:
        return false;
    }
}

static void cb_video(const void *data, unsigned width, unsigned height, size_t pitch) {
    if (!g_ren || width == 0 || height == 0) return;
    if (!g_tex || g_tex_w != width || g_tex_h != height) {
        if (g_tex) SDL_DestroyTexture(g_tex);
        g_tex = SDL_CreateTexture(g_ren, SDL_PIXELFORMAT_ARGB8888, SDL_TEXTUREACCESS_STREAMING, (int)width, (int)height);
        g_tex_w = width;
        g_tex_h = height;
    }
    if (data && g_tex) {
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

static int16_t cb_input_state(unsigned port, unsigned device, unsigned index, unsigned id) {
    (void)index;
    if (device != RETRO_DEVICE_JOYPAD || port >= 4) return 0;
    SDL_GameController *pad = g_pads[port];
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
    if (argc != 4 || strcmp(argv[1], "--adapter") != 0) {
        fprintf(stderr, "usage: couchmix-libretro --adapter <name> /app/payload/<rom>\n");
        return 2;
    }
    const char *adapter = argv[2];
    const char *rom_path = argv[3];
    if (!valid_payload_path(rom_path)) {
        fprintf(stderr, "couchmix-libretro: refused payload path %s\n", rom_path);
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
    g_win = SDL_CreateWindow("Couchmix", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED, 1920, 1080, wflags);
    if (!g_win) {
        fprintf(stderr, "couchmix-libretro: SDL_CreateWindow failed: %s\n", SDL_GetError());
        SDL_Quit();
        dlclose(core.handle);
        return 1;
    }
    g_ren = SDL_CreateRenderer(g_win, -1, SDL_RENDERER_ACCELERATED | SDL_RENDERER_PRESENTVSYNC);
    if (!g_ren) g_ren = SDL_CreateRenderer(g_win, -1, SDL_RENDERER_SOFTWARE);
    SDL_ShowCursor(SDL_DISABLE);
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
    if (!sys_info.need_fullpath) {
        FILE *fp = fopen(rom_path, "rb");
        if (!fp) {
            fprintf(stderr, "couchmix-libretro: cannot open %s\n", rom_path);
            goto fail;
        }
        fseek(fp, 0, SEEK_END);
        long sz = ftell(fp);
        fseek(fp, 0, SEEK_SET);
        if (sz <= 0 || sz > 128L * 1024 * 1024) {
            fclose(fp);
            goto fail;
        }
        rom_buf = (uint8_t *)malloc((size_t)sz);
        if (!rom_buf || fread(rom_buf, 1, (size_t)sz, fp) != (size_t)sz) {
            fclose(fp);
            goto fail;
        }
        fclose(fp);
        ginfo.data = rom_buf;
        ginfo.size = (size_t)sz;
    }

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
    }

    save_sram_if_dirty(&core, true);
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
    core.deinit();
    if (g_ren) SDL_DestroyRenderer(g_ren);
    if (g_win) SDL_DestroyWindow(g_win);
    SDL_Quit();
    dlclose(core.handle);
    return 1;
}
