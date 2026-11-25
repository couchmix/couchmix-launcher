/* couchmix-shim.so: preloaded into every game the runner starts
 * (docs/MILESTONE_021.md, "The runner contract").
 *
 * It is how the supervisor sees a native game, which links nothing of ours:
 *
 *   - a line on COUCHMIX_HEARTBEAT_FD after each frame the game presents
 *     (eglSwapBuffers, vkQueuePresentKHR, SDL_GL_SwapWindow,
 *     SDL_RenderPresent, SDL_UpdateWindowSurface[Rects]; by name through
 *     dlsym too, as GLFW takes eglSwapBuffers, and Vulkan's instance and
 *     device proc-address queries, as Godot takes vkQueuePresentKHR):
 *       I 1 <save max> <us>   once, before the first frame: loaded
 *       F <frame> <us>        a frame
 *       H <frame> <us>        alive on a still screen: presenting nothing
 *                             but reaching an idle checkpoint, every 0.5 s
 *       S <frame> <us>        paused (the frame loop stops here)
 *       P <frame> <us>        still paused, alive: every 0.5 s
 *       R <frame> <us>        resumed
 *       D <w> <h> <us>        the size the game draws at, its presented
 *                             Vulkan swapchain or Wayland buffers,
 *                             when it changes (not a heartbeat)
 *     us is CLOCK_MONOTONIC in microseconds, the supervisor's clock. A
 *     game that presents only when its picture changes (a menu waiting for
 *     a key) is alive while it pumps events (SDL_PollEvent, SDL_PumpEvents,
 *     SDL_WaitEvent[Timeout], the waits taken a quarter second at a time);
 *     Bundled engines can instead use a nonblocking poll or short sleep
 *     on their main or presenting thread. These are cooperative checkpoints,
 *     not proof of useful work; a loop that keeps polling counts alive.
 *   - a pause: COUCHMIX_CONTROL_FD carries one byte at a time from the
 *     supervisor, S (pause), R (resume), Q (quitting: let a paused game
 *     go, to the SIGTERM that follows, or the close of its window that
 *     went before; a playing one's sound faded out). A thread reads it;
 *     the next present blocks while paused, or on a still screen the
 *     next event pump. SDL's events are pumped while it waits, so the
 *     game's Wayland connection stays drained, and an SDL_QUIT (SIGTERM)
 *     lets it go. Pads need nothing here: couchmix-input lets the game's
 *     pads go at a pause and passes on only what changes after.
 *   - audio faded out at a pause and in at the resume: SDL2's callbacks
 *     aren't called while paused (the device plays silence); SDL3's
 *     devices, and OpenAL's (by their contexts' listener gain), have
 *     their gain ramped, then are paused. PulseAudio S16LE writes are
 *     ramped and their producer waits. A quit lets them go silent, and
 *     a quit while the game plays fades them out first, as the Q comes.
 *   - the pause notice, the shim's two exports, for a game that wants to
 *     know of a pause (Defold's couchmix extension, by dlsym):
 *     couchmix_pause_notice(1) gives it one frame more after an S before
 *     its present stops it, and couchmix_pause_state() says a pause is
 *     coming or has been (below).
 *   - COUCHMIX_APP_ID: every xdg_toplevel the game makes has it as its
 *     app id (wl_proxy_marshal_array_flags), whether or not the game sets
 *     one (GLFW doesn't), so the compositor's rules and the supervisor's
 *     focus and close find the window.
 *   - COUCHMIX_HIDE_CURSOR=1: no pointer over the game's windows. Every
 *     cursor it sets (wl_pointer.set_cursor, a surface: GLFW's way) is
 *     set as none, and so is every cursor shape it asks for
 *     (wp_cursor_shape_device_v1.set_shape: SDL's way, which the
 *     compositor draws from its own theme).
 *   - COUCHMIX_HIDE_SCALE=1: every output looks to the game as if it
 *     were at scale 1, at its logical size: a 4K TV at scale 2 is a
 *     1920x1080 screen, and the game draws 1920x1080 for the compositor to
 *     scale up (wl_output's scale and mode, wl_surface's preferred buffer
 *     scale and wp_fractional_scale_v1's, through the listeners the game
 *     gives wl_proxy_add_listener and the dispatchers it gives
 *     wl_proxy_add_dispatcher).
 *   - COUCHMIX_FULLSCREEN=1: SDL2 and SDL3 windows are made fullscreen:
 *     a window SDL2 opens is made desktop fullscreen, unless the game
 *     asked for fullscreen itself (its own mode, scaled to the screen).
 *   - COUCHMIX_VRAM_BUDGET=<bytes>: statelessly clamps each Vulkan
 *     physical-device memory heap's reported size
 *     (vkGetPhysicalDeviceMemoryProperties and
 *     vkGetPhysicalDeviceMemoryProperties2[KHR]) and any chained
 *     VK_EXT_memory_budget heapBudget to at most <bytes>, so Vulkan
 *     allocators on unified-memory boards size pools to the game's budget
 *     instead of total board RAM.
 *   - COUCHMIX_HIDE_SHADER_CACHE=1: keeps driver shader/pipeline disk caching
 *     in Mesa's /var/cache/mesa instead of letting engines duplicate compiled
 *     GPU binaries into /save. Hides EGL_ANDROID_blob_cache
 *     (eglSetBlobCacheFuncsANDROID), reports GL_NUM_PROGRAM_BINARY_FORMATS=0
 *     and hides GL_{ARB,OES}_get_program_binary, and returns 0 bytes from
 *     vkGetPipelineCacheData.
 *
 * SDL2 and SDL3 share some names with other arguments (SDL_CreateWindow,
 * SDL_OpenAudioDevice): those hooks take the arguments as raw registers
 * and look at which library they pass the call to.
 *
 * Without COUCHMIX_HEARTBEAT_FD it does nothing but pass the calls on,
 * give windows the app id in COUCHMIX_APP_ID if there is one, hide the
 * cursor with COUCHMIX_HIDE_CURSOR=1 and the scale with
 * COUCHMIX_HIDE_SCALE=1, clamp Vulkan memory heaps with
 * COUCHMIX_VRAM_BUDGET, and hide driver shader-cache export APIs with
 * COUCHMIX_HIDE_SHADER_CACHE=1. */

#define _GNU_SOURCE
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>

#define EXPORT __attribute__((visibility("default")))

/* ── Vulkan physical-device heap clamping (COUCHMIX_VRAM_BUDGET) ───────── */

#define VK_MAX_MEMORY_TYPES 32
#define VK_MAX_MEMORY_HEAPS 16
#define VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_PROPERTIES_2 1000059006
#define VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT 1000237000

struct vk_memory_type {
    uint32_t property_flags;
    uint32_t heap_index;
};
struct vk_memory_heap {
    uint64_t size;
    uint32_t flags;
};
struct vk_physical_device_memory_properties {
    uint32_t memory_type_count;
    struct vk_memory_type memory_types[VK_MAX_MEMORY_TYPES];
    uint32_t memory_heap_count;
    struct vk_memory_heap memory_heaps[VK_MAX_MEMORY_HEAPS];
};
struct vk_base_out {
    int32_t type;
    struct vk_base_out *next;
};
struct vk_physical_device_memory_properties2 {
    int32_t type;
    void *next;
    struct vk_physical_device_memory_properties memory_properties;
};
struct vk_memory_budget_properties_ext {
    int32_t type;
    void *next;
    uint64_t heap_budget[VK_MAX_MEMORY_HEAPS];
    uint64_t heap_usage[VK_MAX_MEMORY_HEAPS];
};
_Static_assert(sizeof(void *) == 8 &&
               sizeof(struct vk_memory_type) == 8 &&
               sizeof(struct vk_memory_heap) == 16 &&
               offsetof(struct vk_memory_heap, size) == 0 &&
               offsetof(struct vk_memory_heap, flags) == 8 &&
               sizeof(struct vk_physical_device_memory_properties) == 520 &&
               offsetof(struct vk_physical_device_memory_properties, memory_type_count) == 0 &&
               offsetof(struct vk_physical_device_memory_properties, memory_types) == 4 &&
               offsetof(struct vk_physical_device_memory_properties, memory_heap_count) == 260 &&
               offsetof(struct vk_physical_device_memory_properties, memory_heaps) == 264 &&
               sizeof(struct vk_physical_device_memory_properties2) == 536 &&
               offsetof(struct vk_physical_device_memory_properties2, type) == 0 &&
               offsetof(struct vk_physical_device_memory_properties2, next) == 8 &&
               offsetof(struct vk_physical_device_memory_properties2, memory_properties) == 16 &&
               sizeof(struct vk_memory_budget_properties_ext) == 272 &&
               offsetof(struct vk_memory_budget_properties_ext, type) == 0 &&
               offsetof(struct vk_memory_budget_properties_ext, next) == 8 &&
               offsetof(struct vk_memory_budget_properties_ext, heap_budget) == 16 &&
               offsetof(struct vk_memory_budget_properties_ext, heap_usage) == 144,
               "Vulkan memory properties 64-bit ABI");

static uint64_t parse_vram_budget(const char *v)
{
    if (!v || *v < '0' || *v > '9')
        return 0;
    int saved_errno = errno;
    errno = 0;
    char *end = NULL;
    unsigned long long n = strtoull(v, &end, 10);
    int err = errno;
    errno = saved_errno;
    if (end == v || *end != '\0' || err == ERANGE)
        return 0;
    return (uint64_t)n;
}

static void vulkan_clamp_memory_properties(struct vk_physical_device_memory_properties *props,
                                           uint64_t budget)
{
    if (!budget || !props)
        return;
    uint32_t count = props->memory_heap_count;
    if (count > VK_MAX_MEMORY_HEAPS)
        count = VK_MAX_MEMORY_HEAPS;
    for (uint32_t i = 0; i < count; i++) {
        if (props->memory_heaps[i].size > budget)
            props->memory_heaps[i].size = budget;
    }
}

static void vulkan_clamp_memory_properties2(struct vk_physical_device_memory_properties2 *props,
                                            uint64_t budget)
{
    if (!budget || !props)
        return;
    vulkan_clamp_memory_properties(&props->memory_properties, budget);
    uint32_t count = props->memory_properties.memory_heap_count;
    if (count > VK_MAX_MEMORY_HEAPS)
        count = VK_MAX_MEMORY_HEAPS;
    struct vk_base_out *ext = props->next;
    for (int guard = 0; ext && guard < 64; guard++, ext = ext->next) {
        if (ext->type == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT) {
            struct vk_memory_budget_properties_ext *mb =
                (struct vk_memory_budget_properties_ext *)ext;
            for (uint32_t i = 0; i < count; i++) {
                if (mb->heap_budget[i] > budget)
                    mb->heap_budget[i] = budget;
            }
        }
    }
}

#ifdef COUCHMIX_VRAM_PORTABLE_TEST
EXPORT uint64_t couchmix_test_parse_vram_budget(const char *v)
{
    return parse_vram_budget(v);
}
EXPORT void couchmix_test_clamp_memory_properties(struct vk_physical_device_memory_properties *props,
                                                  uint64_t budget)
{
    vulkan_clamp_memory_properties(props, budget);
}
EXPORT void couchmix_test_clamp_memory_properties2(struct vk_physical_device_memory_properties2 *props,
                                                   uint64_t budget)
{
    vulkan_clamp_memory_properties2(props, budget);
}
#else
#include <dlfcn.h>
#include <link.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <sys/syscall.h>
#include <unistd.h>

#include "shim_pulse.h"

/* ── SDL2's ABI, as much as the shim needs ─────────────────────────────── */

typedef void (*audio_cb)(void *userdata, uint8_t *stream, int len);
typedef struct {
    int freq;
    uint16_t format;
    uint8_t channels;
    uint8_t silence;
    uint16_t samples;
    uint16_t padding;
    uint32_t size;
    audio_cb callback;
    void *userdata;
} sdl_audio_spec;

#define AUDIO_S16LSB 0x8010
#define AUDIO_S32LSB 0x8020
#define AUDIO_F32LSB 0x8120
#define SDL_WINDOW_FULLSCREEN 0x00000001u
#define SDL_WINDOW_FULLSCREEN_DESKTOP 0x00001001u


/* ── state ─────────────────────────────────────────────────────────────── */

static _Atomic int hb_fd = -1;
static int ctl_fd = -1;
static long long save_max;
static int fullscreen;
static const char *app_id; /* COUCHMIX_APP_ID: every window's, whatever the game asks */
static int hide_cursor;    /* COUCHMIX_HIDE_CURSOR=1: no pointer over the game */
static int hide_scale;     /* COUCHMIX_HIDE_SCALE=1: every output at scale 1, its logical size */
static int hide_shader_cache; /* COUCHMIX_HIDE_SHADER_CACHE=1: let Mesa own driver shader/pipeline caches */
static int live_stream;    /* COUCHMIX_LIVE_STREAM=1: keep frames presenting while Home is open */
static uint64_t vram_budget; /* COUCHMIX_VRAM_BUDGET: max bytes per Vulkan heap; 0 disables */
static _Atomic uint64_t frame;
static _Atomic int started;
static uint64_t last_line_us; /* when a line last went out: the pump's clock */
static __thread int depth; /* a hooked call inside another counts once */

static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;
static int pause_wanted, quitting, live_paused;
/* The pause notice (couchmix_pause_notice, below), under mu. */
static int notice_frames;    /* asked for: 0, stop at the next present, or 1 */
static int notice_left = -1; /* presents left before this pause stops the game; -1: no notice under way */
static unsigned resumes;     /* pauses the game was let go from, other than for a quit */
static unsigned pause_seq, active_pause_seq, done_seq;
static int stopped;          /* threads stopped in the pause (pause_here) */
static int pumper, resuming;
static uint64_t pause_beat_us;

/* Godot's Unix game clock is CLOCK_MONOTONIC_RAW. Keep its elapsed time
 * still while presentation is suspended. MONOTONIC and REALTIME retain
 * host time: the watchdog, pthread deadlines, Mesa and PulseAudio need
 * clocks compatible with kernel waits. One atomic publishes either the
 * running offset or a frozen virtual timestamp, so a reader cannot mix
 * two pauses' state. The high bit is free for centuries of uptime. */
#define RAW_FROZEN (UINT64_C(1) << 63)
static _Atomic uint64_t raw_clock_state;
static _Atomic int raw_clock_enabled;
static uint64_t raw_pause_start, raw_pause_total; /* under mu */
static __thread uint64_t raw_last;
typedef int (*clock_fn)(clockid_t, struct timespec *);
static clock_fn clock_next;

static int host_clock(clockid_t clock, struct timespec *ts)
{
    clock_fn fn = __atomic_load_n(&clock_next, __ATOMIC_ACQUIRE);
    if (!fn) {
        static const char *const versions[] = {"GLIBC_2.17", "GLIBC_2.2.5", "GLIBC_2.0", NULL};
        for (int i = 0; versions[i] && !fn; i++)
            fn = (clock_fn)dlvsym(RTLD_NEXT, "clock_gettime", versions[i]);
        if (fn)
            __atomic_store_n(&clock_next, fn, __ATOMIC_RELEASE);
    }
    return fn ? fn(clock, ts) : (int)syscall(SYS_clock_gettime, clock, ts);
}

static uint64_t raw_ns(void)
{
    struct timespec ts;
    if (host_clock(CLOCK_MONOTONIC_RAW, &ts))
        return 0;
    return (uint64_t)ts.tv_sec * 1000000000u + (uint64_t)ts.tv_nsec;
}

EXPORT int clock_gettime(clockid_t clock, struct timespec *ts)
{
    if (clock != CLOCK_MONOTONIC_RAW || !atomic_load(&raw_clock_enabled))
        return host_clock(clock, ts);
    uint64_t state;
    int rc;
    do {
        state = atomic_load(&raw_clock_state);
        rc = host_clock(clock, ts);
        if (rc)
            return rc;
        /* If resume changed the offset after the timestamp was sampled,
         * sample again. No pause-state locks, including in signal handlers. */
    } while (state != atomic_load(&raw_clock_state));
    uint64_t t = (uint64_t)ts->tv_sec * 1000000000u + (uint64_t)ts->tv_nsec;
    t = state & RAW_FROZEN ? state & ~RAW_FROZEN : (t > state ? t - state : 0);
    if (t < raw_last)
        t = raw_last;
    raw_last = t;
    ts->tv_sec = (time_t)(t / 1000000000u);
    ts->tv_nsec = (long)(t % 1000000000u);
    return rc;
}

/* A stock Godot bundles SDL, so SDL's pump isn't interposable. Its main
 * loop polls events without waiting; some paths also sleep briefly. With
 * separate-thread rendering (Godot thread_model=2), presentation runs on a
 * render thread while the initial main thread runs that loop. Only calls
 * directly from the executable on the initial main thread or the presenting
 * thread are checkpoints; Wayland's background dispatcher, worker threads,
 * and driver/library waits cannot keep a stuck game alive or acknowledge Home. */
static pthread_t main_thread;
static _Atomic int have_main_thread;
static pthread_t presenting_thread;
static _Atomic int have_presenting_thread;
static struct { uintptr_t begin, end; } game_text[16];
static int game_text_count;

static int executable_text(struct dl_phdr_info *info, size_t size, void *data)
{
    if (info->dlpi_name && *info->dlpi_name)
        return 0;
    for (int i = 0; i < info->dlpi_phnum && game_text_count < 16; i++) {
        const ElfW(Phdr) *p = &info->dlpi_phdr[i];
        if (p->p_type != PT_LOAD || !(p->p_flags & PF_X))
            continue;
        game_text[game_text_count].begin = info->dlpi_addr + p->p_vaddr;
        game_text[game_text_count++].end = info->dlpi_addr + p->p_vaddr + p->p_memsz;
    }
    return 1;
}

static int main_loop_caller(void *caller)
{
    if (atomic_load(&hb_fd) < 0 || !atomic_load(&have_presenting_thread))
        return 0;
    pthread_t self = pthread_self();
    if (!((atomic_load(&have_main_thread) && pthread_equal(self, main_thread)) ||
          pthread_equal(self, presenting_thread)))
        return 0;
    uintptr_t addr = (uintptr_t)caller;
    for (int i = 0; i < game_text_count; i++)
        if (addr >= game_text[i].begin && addr < game_text[i].end)
            return 1;
    return 0;
}

static uint64_t now_us(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000u + (uint64_t)ts.tv_nsec / 1000u;
}

/* One write of under PIPE_BUF bytes: atomic, so lines from the game's own
 * load progress (A lines) can't interleave with ours. With the supervisor
 * gone the pipe has no reader: SIGPIPE would kill the game before the next
 * supervisor could SIGTERM it to save, so it's held off for the write and
 * swallowed, and the heartbeat stops. */
static void send_line(const char *line, int n)
{
    int fd = hb_fd;
    if (fd < 0)
        return;
    sigset_t pipe_set, old;
    sigemptyset(&pipe_set);
    sigaddset(&pipe_set, SIGPIPE);
    pthread_sigmask(SIG_BLOCK, &pipe_set, &old);
    ssize_t r;
    while ((r = write(fd, line, (size_t)n)) < 0 && errno == EINTR)
        ;
    __atomic_store_n(&last_line_us, now_us(), __ATOMIC_RELEASE);
    if (r < 0 && errno == EPIPE) {
        atomic_store(&hb_fd, -1);
        struct timespec zero = {0, 0};
        sigset_t pending;
        sigpending(&pending);
        if (sigismember(&pending, SIGPIPE) && !sigismember(&old, SIGPIPE))
            sigtimedwait(&pipe_set, NULL, &zero);
    }
    pthread_sigmask(SIG_SETMASK, &old, NULL);
}

static void beat(char kind, unsigned long long a, unsigned long long b)
{
    char line[64];
    int n = snprintf(line, sizeof line, "%c %llu %llu\n", kind, a, b);
    send_line(line, n);
}

static long envnum(const char *k, long dflt)
{
    const char *v = getenv(k);
    if (!v || !*v)
        return dflt;
    char *end;
    long n = strtol(v, &end, 10);
    return *end ? dflt : n;
}

__attribute__((constructor)) static void shim_init(void)
{
    pthread_condattr_t cattr;
    if (pthread_condattr_init(&cattr) == 0) {
        pthread_condattr_setclock(&cattr, CLOCK_MONOTONIC);
        pthread_cond_init(&cv, &cattr);
        pthread_condattr_destroy(&cattr);
    }
    main_thread = pthread_self();
    atomic_store(&have_main_thread, 1);
    int fd = (int)envnum("COUCHMIX_HEARTBEAT_FD", -1);
    atomic_store(&hb_fd, fd);
    atomic_store(&raw_clock_enabled, fd >= 0);
    live_stream = envnum("COUCHMIX_LIVE_STREAM", 0) == 1;
    cm_pulse_enable(fd >= 0);
    cm_pulse_set_live_stream(live_stream);
    ctl_fd = (int)envnum("COUCHMIX_CONTROL_FD", -1);
    save_max = envnum("COUCHMIX_SAVE_MAX", 0);
    fullscreen = envnum("COUCHMIX_FULLSCREEN", 0) == 1;
    const char *aid = getenv("COUCHMIX_APP_ID");
    app_id = aid && *aid ? strdup(aid) : NULL;
    hide_cursor = envnum("COUCHMIX_HIDE_CURSOR", 0) == 1;
    dl_iterate_phdr(executable_text, NULL);
    hide_scale = envnum("COUCHMIX_HIDE_SCALE", 0) == 1;
    hide_shader_cache = envnum("COUCHMIX_HIDE_SHADER_CACHE", 0) == 1;
    vram_budget = parse_vram_budget(getenv("COUCHMIX_VRAM_BUDGET"));
}

/* 2 or 3: the SDL whose function fn is (0: neither, or can't tell). */
static int sdl_major(void *fn)
{
    Dl_info info;
    if (!fn || !dladdr(fn, &info) || !info.dli_fname)
        return 0;
    return strstr(info.dli_fname, "libSDL3") ? 3 : strstr(info.dli_fname, "libSDL2") ? 2 : 0;
}

/* libc's dlsym: by version, since dlsym itself would find this one.
 * (2.34 moved it from libdl into libc; the older versions are its
 * aliases there, and libdl's before.) */
typedef void *(*dlsym_fn)(void *, const char *);
static dlsym_fn libc_dlsym;

static dlsym_fn libc_dlsym_find(void)
{
    static const char *const versions[] = {"GLIBC_2.34", "GLIBC_2.17", "GLIBC_2.2.5", "GLIBC_2.0", NULL};
    for (int i = 0; versions[i]; i++) {
        void *p = dlvsym(RTLD_NEXT, "dlsym", versions[i]);
        if (p)
            return (dlsym_fn)p;
    }
    fprintf(stderr, "couchmix-shim: no dlsym to pass the call on to\n");
    abort();
}

static dlsym_fn get_libc_dlsym(void)
{
    dlsym_fn fn = __atomic_load_n(&libc_dlsym, __ATOMIC_ACQUIRE);
    if (!fn) {
        fn = libc_dlsym_find();
        __atomic_store_n(&libc_dlsym, fn, __ATOMIC_RELEASE);
    }
    return fn;
}

static void *real(const char *name)
{
    void *p = get_libc_dlsym()(RTLD_NEXT, name);
    if (!p) {
        fprintf(stderr, "couchmix-shim: no %s to pass the call on to\n", name);
        abort();
    }
    return p;
}

/* name in the library soname, already loaded: through RTLD_NEXT, or, for
 * a library loaded RTLD_LOCAL (GLFW's libwayland-client, Mesa's under
 * libglvnd's EGL), which RTLD_NEXT doesn't search, its own handle. The
 * shim's dlsym would answer a hooked name with the shim's wrapper: libc's,
 * here. NULL if it isn't loaded. */
static void *find_in(const char *soname, const char *name)
{
    dlsym_fn fn = get_libc_dlsym();
    void *p = fn(RTLD_NEXT, name);
    if (!p) {
        void *lib = dlopen(soname, RTLD_LAZY | RTLD_NOLOAD);
        if (lib) {
            p = fn(lib, name);
            dlclose(lib); /* still loaded: whoever called us has it */
        }
    }
    return p;
}

/* name in the library fn is in, by that library's own handle: one loaded
 * RTLD_LOCAL, or under a soname of its own (a cart's), which neither
 * RTLD_NEXT nor find_in's soname finds; and of two, fn's. NULL if it
 * hasn't one. */
static void *beside(void *fn, const char *name)
{
    Dl_info info;
    void *lib;
    if (!fn || !dladdr(fn, &info) || !info.dli_fname || !*info.dli_fname ||
        !(lib = dlopen(info.dli_fname, RTLD_LAZY | RTLD_NOLOAD)))
        return NULL;
    void *p = get_libc_dlsym()(lib, name);
    dlclose(lib); /* still loaded: fn is in it */
    return p;
}

static void *real_in(const char *soname, const char *name)
{
    void *p = find_in(soname, name);
    if (!p) {
        fprintf(stderr, "couchmix-shim: no %s to pass the call on to\n", name);
        abort();
    }
    return p;
}

/* Per-hook target pointers for SDL symbols (populated via dlsym() when SDL
 * is dlopen()ed with RTLD_LOCAL, or via RTLD_NEXT on direct link). */
typedef uint64_t (*raw1)(uint64_t);
typedef uint64_t (*raw2)(uint64_t, uint64_t);
typedef uint64_t (*raw5)(uint64_t, uint64_t, uint64_t, uint64_t, uint64_t);
typedef void *(*raw6)(uint64_t, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t);

static int (*SDL_GL_SwapWindow_next)(void *);
static int (*SDL_RenderPresent_next)(void *);
static int (*SDL_UpdateWindowSurface_next)(void *);
static int (*SDL_UpdateWindowSurfaceRects_next)(void *, const void *, int);
static raw6 SDL_CreateWindow_next;
static raw5 SDL_OpenAudioDevice_next;
static int (*SDL_OpenAudio_next)(sdl_audio_spec *, sdl_audio_spec *);
static void (*SDL_CloseAudioDevice_next)(uint32_t);
static void (*SDL_CloseAudio_next)(void);
static int (*SDL_QueueAudio_next)(uint32_t, const void *, uint32_t);
static void *(*SDL_OpenAudioDeviceStream_next)(uint32_t, const void *, void *, void *);
static raw1 SDL_PollEvent_next;
static void (*SDL_PumpEvents_next)(void);
static raw1 SDL_WaitEvent_next;
static raw2 SDL_WaitEventTimeout_next;

/* Find an SDL symbol via RTLD_NEXT, or beside any SDL hook already resolved
 * when libSDL2/libSDL3 was dlopen()ed with RTLD_LOCAL. */
static void *sdl_find(const char *name)
{
    void *p = get_libc_dlsym()(RTLD_NEXT, name);
    if (p)
        return p;
    void *anchors[] = {
        (void *)__atomic_load_n(&SDL_WaitEvent_next, __ATOMIC_ACQUIRE),
        (void *)__atomic_load_n(&SDL_WaitEventTimeout_next, __ATOMIC_ACQUIRE),
        (void *)__atomic_load_n(&SDL_PollEvent_next, __ATOMIC_ACQUIRE),
        (void *)__atomic_load_n(&SDL_PumpEvents_next, __ATOMIC_ACQUIRE),
        (void *)__atomic_load_n(&SDL_CreateWindow_next, __ATOMIC_ACQUIRE),
        (void *)__atomic_load_n(&SDL_GL_SwapWindow_next, __ATOMIC_ACQUIRE),
        (void *)__atomic_load_n(&SDL_RenderPresent_next, __ATOMIC_ACQUIRE),
        (void *)__atomic_load_n(&SDL_UpdateWindowSurface_next, __ATOMIC_ACQUIRE),
        (void *)__atomic_load_n(&SDL_UpdateWindowSurfaceRects_next, __ATOMIC_ACQUIRE),
        (void *)__atomic_load_n(&SDL_OpenAudioDevice_next, __ATOMIC_ACQUIRE),
        (void *)__atomic_load_n(&SDL_OpenAudioDeviceStream_next, __ATOMIC_ACQUIRE),
        (void *)__atomic_load_n(&SDL_OpenAudio_next, __ATOMIC_ACQUIRE),
        (void *)__atomic_load_n(&SDL_CloseAudioDevice_next, __ATOMIC_ACQUIRE),
        (void *)__atomic_load_n(&SDL_CloseAudio_next, __ATOMIC_ACQUIRE),
    };
    for (size_t i = 0; i < sizeof anchors / sizeof anchors[0]; i++) {
        if (anchors[i] && (p = beside(anchors[i], name)))
            return p;
    }
    return NULL;
}

/* ── the control thread ────────────────────────────────────────────────── */

static void audio_pause(int pause, int quit);
static void audio_quit(void);

static void *control(void *arg)
{
    char c;
    for (;;) {
        if (live_stream) {
            pthread_mutex_lock(&mu);
            int lp = live_paused && !quitting;
            pthread_mutex_unlock(&mu);
            struct pollfd pfd = {ctl_fd, POLLIN, 0};
            int pr = poll(&pfd, 1, lp ? 100 : -1);
            if (pr < 0) {
                if (errno == EINTR)
                    continue;
                break;
            }
            if (pr == 0) {
                uint64_t now = now_us();
                int emit_p = 0;
                pthread_mutex_lock(&mu);
                if (live_paused && !quitting && now > pause_beat_us && now - pause_beat_us >= 500000) {
                    pause_beat_us = now;
                    emit_p = 1;
                }
                pthread_mutex_unlock(&mu);
                if (emit_p)
                    beat('P', atomic_load(&frame), now);
                continue;
            }
        }
        ssize_t n = read(ctl_fd, &c, 1);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            break; /* the supervisor is gone: the next one SIGTERMs the game */
        if (live_stream) {
            int do_pause = 0, do_resume = 0, do_quit_paused = 0, do_quit_playing = 0;
            uint64_t ts = 0;
            pthread_mutex_lock(&mu);
            if (c == 'S') {
                if (!quitting && !live_paused) {
                    pause_seq++;
                    pause_wanted = 1;
                    live_paused = 1;
                    pause_beat_us = ts = now_us();
                    do_pause = 1;
                }
            } else if (c == 'R') {
                if (!quitting && live_paused) {
                    pause_wanted = 0;
                    live_paused = 0;
                    resumes++;
                    do_resume = 1;
                }
            } else if (c == 'Q') {
                if (!quitting) {
                    if (live_paused)
                        do_quit_paused = 1;
                    else
                        do_quit_playing = 1;
                }
                quitting = 1;
                pause_wanted = 0;
                live_paused = 0;
            }
            pthread_cond_broadcast(&cv);
            pthread_mutex_unlock(&mu);
            if (do_pause) {
                beat('S', atomic_load(&frame), ts);
                audio_pause(1, 0);
            } else if (do_resume) {
                audio_pause(0, 0);
                beat('R', atomic_load(&frame), now_us());
            } else if (do_quit_paused) {
                audio_pause(0, 1);
            } else if (do_quit_playing) {
                audio_quit();
            }
            continue;
        }
        int fade_now = 0;
        pthread_mutex_lock(&mu);
        if (c == 'S') {
            if (!pause_wanted && !quitting)
                pause_seq++;
            pause_wanted = 1;
        } else if (c == 'R')
            pause_wanted = 0;
        else if (c == 'Q') {
            fade_now = !quitting && !stopped; /* playing: no pause to let go silent */
            quitting = 1, pause_wanted = 0;
        }
        pthread_cond_broadcast(&cv);
        pthread_mutex_unlock(&mu);
        if (fade_now)
            audio_quit();
    }
    return NULL;
}

/* ── audio: fades around a pause ───────────────────────────────────────── */

/* QUIET: resumed for a quit, the game's callback called (a game may wait
 * for its sound to drain as it goes) and its sound not played; FADING_QUIET,
 * a quit while it plays, the next callback ramped down on the way there. */
enum { PLAYING, FADING_OUT, MUTED, FADING_IN, QUIET, FADING_QUIET };

struct device {
    uint32_t id; /* 0: free */
    audio_cb cb;
    void *userdata;
    uint16_t format;
    uint8_t channels;
    uint8_t silence;
    int queued;  /* live_stream SDL_QueueAudio device (cb == NULL) */
    _Atomic int state;
};

#define MAX_DEVICES 8
static struct device devices[MAX_DEVICES];
static pthread_mutex_t dev_mu = PTHREAD_MUTEX_INITIALIZER;
/* Protected by dev_mu; updated by audio_pause() and audio_quit(). */
static int audio_paused_active;
static int audio_quitting_active;

static int current_audio_initial_state(void);
static void sdl3_ensure_init(void);
static void oal_mute_new_ctx(void *ctx, void *dev);

static void ramp(struct device *d, uint8_t *stream, int len, int up)
{
    int ch = d->channels ? d->channels : 1;
    if (d->format == AUDIO_F32LSB) {
        float *s = (float *)stream;
        int frames = len / (int)(sizeof(float) * ch);
        for (int i = 0; i < frames; i++) {
            float g = frames > 1 ? (float)i / (float)(frames - 1) : 1.0f;
            g = up ? g : 1.0f - g;
            for (int c = 0; c < ch; c++)
                s[i * ch + c] *= g;
        }
    } else if (d->format == AUDIO_S16LSB) {
        int16_t *s = (int16_t *)stream;
        int frames = len / (int)(sizeof(int16_t) * ch);
        for (int i = 0; i < frames; i++) {
            float g = frames > 1 ? (float)i / (float)(frames - 1) : 1.0f;
            g = up ? g : 1.0f - g;
            for (int c = 0; c < ch; c++)
                s[i * ch + c] = (int16_t)((float)s[i * ch + c] * g);
        }
    } else if (d->format == AUDIO_S32LSB) {
        int32_t *s = (int32_t *)stream;
        int frames = len / (int)(sizeof(int32_t) * ch);
        for (int i = 0; i < frames; i++) {
            double g = frames > 1 ? (double)i / (double)(frames - 1) : 1.0;
            g = up ? g : 1.0 - g;
            for (int c = 0; c < ch; c++)
                s[i * ch + c] = (int32_t)((double)s[i * ch + c] * g);
        }
    } else if (!up) {
        memset(stream, d->silence, (size_t)len); /* no ramp for this format: a cut */
    }
}

static void wrapped_cb(void *userdata, uint8_t *stream, int len)
{
    struct device *d = userdata;
    int st = atomic_load(&d->state);
    if (st == MUTED) {
        if (live_stream)
            d->cb(d->userdata, stream, len);
        memset(stream, d->silence, (size_t)len);
        return;
    }
    d->cb(d->userdata, stream, len);
    if (st == QUIET) {
        memset(stream, d->silence, (size_t)len);
    } else if (st == FADING_OUT || st == FADING_QUIET) {
        ramp(d, stream, len, 0);
        atomic_store(&d->state, st == FADING_OUT ? MUTED : QUIET);
    } else if (st == FADING_IN) {
        ramp(d, stream, len, 1);
        atomic_store(&d->state, PLAYING);
    }
}

/* Must be called with dev_mu held (lock order: fade_mu -> dev_mu -> mu). */
static int current_audio_initial_state(void)
{
    pthread_mutex_lock(&mu);
    int is_quitting = quitting;
    int is_paused = live_stream ? live_paused : (stopped > 0 && pause_wanted);
    pthread_mutex_unlock(&mu);
    if (is_quitting || audio_quitting_active)
        return QUIET;
    if (is_paused || audio_paused_active)
        return MUTED;
    return PLAYING;
}

static struct device *wrap_spec(const sdl_audio_spec *desired, sdl_audio_spec *copy)
{
    if (hb_fd < 0 || !desired || !desired->callback)
        return NULL; /* inactive, or queued audio: SDL drains the queue */
    pthread_mutex_lock(&dev_mu);
    int init_state = current_audio_initial_state();
    struct device *d = NULL;
    for (int i = 0; i < MAX_DEVICES && !d; i++)
        if (devices[i].cb == NULL && !devices[i].queued)
            d = &devices[i];
    if (d) {
        d->cb = desired->callback;
        d->userdata = desired->userdata;
        d->format = desired->format;
        d->channels = desired->channels;
        d->silence = 0;
        d->queued = 0;
        atomic_store(&d->state, init_state);
        *copy = *desired;
        copy->callback = wrapped_cb;
        copy->userdata = d;
    }
    pthread_mutex_unlock(&dev_mu);
    return d;
}

static void track_queued_sdl2(uint32_t id, const sdl_audio_spec *spec)
{
    if (!live_stream || !id || !spec || hb_fd < 0)
        return;
    pthread_mutex_lock(&dev_mu);
    int init_state = current_audio_initial_state();
    for (int i = 0; i < MAX_DEVICES; i++) {
        if (devices[i].cb == NULL && !devices[i].queued) {
            devices[i].id = id;
            devices[i].cb = NULL;
            devices[i].userdata = NULL;
            devices[i].format = spec->format;
            devices[i].channels = spec->channels;
            devices[i].silence = spec->silence;
            devices[i].queued = 1;
            atomic_store(&devices[i].state, init_state);
            break;
        }
    }
    pthread_mutex_unlock(&dev_mu);
}

static void opened(struct device *d, uint32_t id, const sdl_audio_spec *obtained)
{
    if (!d)
        return;
    if (!id) { /* the open failed: free the slot */
        d->cb = NULL;
        d->queued = 0;
        return;
    }
    d->id = id;
    if (obtained) {
        d->format = obtained->format;
        d->channels = obtained->channels;
        d->silence = obtained->silence;
    }
}

static void track3(uint32_t dev);

EXPORT uint64_t SDL_OpenAudioDevice(uint64_t r0, uint64_t r1, uint64_t r2, uint64_t r3, uint64_t r4)
{
    static int major;
    raw5 next = __atomic_load_n(&SDL_OpenAudioDevice_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (raw5)real("SDL_OpenAudioDevice");
        __atomic_store_n(&SDL_OpenAudioDevice_next, next, __ATOMIC_RELEASE);
    }
    int m = __atomic_load_n(&major, __ATOMIC_ACQUIRE);
    if (!m) {
        m = sdl_major((void *)next);
        __atomic_store_n(&major, m ? m : -1, __ATOMIC_RELEASE);
    }
    if (m == 3) { /* (devid, spec): a logical device, ours to pause */
        uint32_t id = (uint32_t)next(r0, r1, r2, r3, r4);
        track3(id);
        return id;
    }
    /* SDL2: (device, iscapture, desired, obtained, allowed_changes) */
    const char *device = (const char *)r0;
    int iscapture = (int)r1, allowed_changes = (int)r4;
    const sdl_audio_spec *desired = (const sdl_audio_spec *)r2;
    sdl_audio_spec *obtained = (sdl_audio_spec *)r3;
    uint32_t (*next2)(const char *, int, const sdl_audio_spec *, sdl_audio_spec *, int) = (void *)next;
    sdl_audio_spec copy;
    struct device *d = iscapture ? NULL : wrap_spec(desired, &copy);
    int want_queued = !iscapture && !d && live_stream && hb_fd >= 0 && desired && !desired->callback;
    sdl_audio_spec got;
    uint32_t id = next2(device, iscapture, d ? &copy : desired,
                        obtained ? obtained : ((d || want_queued) ? &got : NULL),
                        allowed_changes);
    opened(d, id, obtained ? obtained : (d ? &got : NULL));
    if (want_queued && id)
        track_queued_sdl2(id, obtained ? obtained : &got);
    if (d && obtained) { /* the game sees its own callback in what it got */
        obtained->callback = d->cb;
        obtained->userdata = d->userdata;
    }
    return id;
}

EXPORT int SDL_QueueAudio(uint32_t id, const void *data, uint32_t len)
{
    int (*next)(uint32_t, const void *, uint32_t) = __atomic_load_n(&SDL_QueueAudio_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = real("SDL_QueueAudio");
        __atomic_store_n(&SDL_QueueAudio_next, next, __ATOMIC_RELEASE);
    }
    if (!live_stream || hb_fd < 0 || !data || !len)
        return next(id, data, len);
    struct device snap = {0};
    int st = PLAYING;
    int found = 0;
    pthread_mutex_lock(&dev_mu);
    for (int i = 0; i < MAX_DEVICES; i++) {
        if (devices[i].queued && devices[i].id == id) {
            snap.format = devices[i].format;
            snap.channels = devices[i].channels;
            snap.silence = devices[i].silence;
            st = atomic_load(&devices[i].state);
            if (st == FADING_OUT)
                atomic_store(&devices[i].state, MUTED);
            else if (st == FADING_QUIET)
                atomic_store(&devices[i].state, QUIET);
            else if (st == FADING_IN)
                atomic_store(&devices[i].state, PLAYING);
            found = 1;
            break;
        }
    }
    pthread_mutex_unlock(&dev_mu);
    if (!found || st == PLAYING)
        return next(id, data, len);
    uint8_t *buf = malloc(len);
    if (!buf)
        return next(id, data, len);
    if (st == MUTED || st == QUIET) {
        memset(buf, snap.silence, len);
    } else {
        memcpy(buf, data, len);
        ramp(&snap, buf, (int)len, st == FADING_IN);
    }
    int rc = next(id, buf, len);
    free(buf);
    return rc;
}

EXPORT int SDL_OpenAudio(sdl_audio_spec *desired, sdl_audio_spec *obtained)
{
    int (*next)(sdl_audio_spec *, sdl_audio_spec *) = __atomic_load_n(&SDL_OpenAudio_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = real("SDL_OpenAudio");
        __atomic_store_n(&SDL_OpenAudio_next, next, __ATOMIC_RELEASE);
    }
    sdl_audio_spec copy;
    struct device *d = wrap_spec(desired, &copy);
    sdl_audio_spec got;
    int rc = next(d ? &copy : desired, obtained ? obtained : (d ? &got : NULL));
    /* SDL_OpenAudio is device 1; with obtained NULL, SDL changed desired. */
    sdl_audio_spec *spec = obtained ? obtained : (d ? &got : NULL);
    if (d && !obtained) {
        desired->format = got.format, desired->channels = got.channels, desired->silence = got.silence;
        desired->samples = got.samples, desired->size = got.size, desired->freq = got.freq;
    }
    opened(d, rc == 0 ? 1 : 0, spec);
    if (d && obtained) {
        obtained->callback = d->cb;
        obtained->userdata = d->userdata;
    }
    return rc;
}

static void untrack3(uint32_t dev);

EXPORT void SDL_CloseAudioDevice(uint32_t id)
{
    void (*next)(uint32_t) = __atomic_load_n(&SDL_CloseAudioDevice_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = real("SDL_CloseAudioDevice");
        __atomic_store_n(&SDL_CloseAudioDevice_next, next, __ATOMIC_RELEASE);
    }
    next(id); /* the callback is done once this returns */
    untrack3(id);
    pthread_mutex_lock(&dev_mu);
    for (int i = 0; i < MAX_DEVICES; i++)
        if (devices[i].id == id)
            devices[i].id = 0, devices[i].cb = NULL, devices[i].queued = 0;
    pthread_mutex_unlock(&dev_mu);
}

EXPORT void SDL_CloseAudio(void)
{
    void (*next)(void) = __atomic_load_n(&SDL_CloseAudio_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = real("SDL_CloseAudio");
        __atomic_store_n(&SDL_CloseAudio_next, next, __ATOMIC_RELEASE);
    }
    next();
    pthread_mutex_lock(&dev_mu);
    for (int i = 0; i < MAX_DEVICES; i++)
        if (devices[i].id == 1)
            devices[i].id = 0, devices[i].cb = NULL;
    pthread_mutex_unlock(&dev_mu);
}

/* SDL3: logical devices the game opened (SDL_OpenAudioDevice, or the one
 * behind SDL_OpenAudioDeviceStream). A pause ramps each one's gain down
 * over FADE_MS and pauses it, unless the game had paused it itself; the
 * resume undoes that. */
#define FADE_MS 40
static struct {
    uint32_t id;
    float gain;
    int paused_by_us;
} dev3[MAX_DEVICES];

static struct {
    float (*get_gain)(uint32_t);
    _Bool (*set_gain)(uint32_t, float);
    _Bool (*pause)(uint32_t), (*resume)(uint32_t), (*paused)(uint32_t);
} sdl3;
static pthread_mutex_t sdl3_init_mu = PTHREAD_MUTEX_INITIALIZER;

static void sdl3_ensure_init(void)
{
    if (__atomic_load_n(&sdl3.set_gain, __ATOMIC_ACQUIRE))
        return;
    pthread_mutex_lock(&sdl3_init_mu);
    if (!sdl3.set_gain) {
        float (*get_gain)(uint32_t) = sdl_find("SDL_GetAudioDeviceGain");
        _Bool (*set_gain)(uint32_t, float) = sdl_find("SDL_SetAudioDeviceGain");
        _Bool (*pause)(uint32_t) = sdl_find("SDL_PauseAudioDevice");
        _Bool (*resume)(uint32_t) = sdl_find("SDL_ResumeAudioDevice");
        _Bool (*paused)(uint32_t) = sdl_find("SDL_AudioDevicePaused");
        if (set_gain && get_gain && pause && resume && paused &&
            sdl_major((void *)set_gain) == 3) {
            sdl3.get_gain = get_gain;
            sdl3.pause = pause;
            sdl3.resume = resume;
            sdl3.paused = paused;
            __atomic_store_n(&sdl3.set_gain, set_gain, __ATOMIC_RELEASE);
        }
    }
    pthread_mutex_unlock(&sdl3_init_mu);
}

static void track3(uint32_t id)
{
    if (!id || hb_fd < 0)
        return;
    sdl3_ensure_init();
    pthread_mutex_lock(&dev_mu);
    int st = current_audio_initial_state();
    for (int i = 0; i < MAX_DEVICES; i++)
        if (!dev3[i].id || dev3[i].id == id) {
            dev3[i].id = id;
            if (st != PLAYING && __atomic_load_n(&sdl3.set_gain, __ATOMIC_ACQUIRE)) {
                float g = sdl3.get_gain(id);
                dev3[i].gain = g < 0 ? 1.0f : g;
                dev3[i].paused_by_us = (st == MUTED);
                sdl3.set_gain(id, 0.0f);
                if (st == MUTED && !live_stream)
                    sdl3.pause(id);
            } else {
                dev3[i].gain = 1.0f;
                dev3[i].paused_by_us = 0;
            }
            break;
        }
    pthread_mutex_unlock(&dev_mu);
}

static void untrack3(uint32_t id)
{
    pthread_mutex_lock(&dev_mu);
    for (int i = 0; i < MAX_DEVICES; i++)
        if (dev3[i].id == id)
            dev3[i].id = 0;
    pthread_mutex_unlock(&dev_mu);
}

EXPORT void *SDL_OpenAudioDeviceStream(uint32_t devid, const void *spec, void *callback, void *userdata)
{
    static uint32_t (*device_of)(void *);
    static int device_of_checked;
    void *(*next)(uint32_t, const void *, void *, void *) =
        __atomic_load_n(&SDL_OpenAudioDeviceStream_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = real("SDL_OpenAudioDeviceStream");
        __atomic_store_n(&SDL_OpenAudioDeviceStream_next, next, __ATOMIC_RELEASE);
    }
    uint32_t (*dev_fn)(void *) = __atomic_load_n(&device_of, __ATOMIC_ACQUIRE);
    if (!dev_fn && !__atomic_load_n(&device_of_checked, __ATOMIC_ACQUIRE)) {
        dev_fn = beside((void *)next, "SDL_GetAudioStreamDevice");
        if (!dev_fn)
            dev_fn = sdl_find("SDL_GetAudioStreamDevice");
        if (dev_fn)
            __atomic_store_n(&device_of, dev_fn, __ATOMIC_RELEASE);
        __atomic_store_n(&device_of_checked, 1, __ATOMIC_RELEASE);
    }
    void *stream = next(devid, spec, callback, userdata);
    if (stream && dev_fn)
        track3(dev_fn(stream));
    return stream;
}

/* OpenAL (OpenAL Soft, couchmix-1's; Defold's sound, Chromium B.S.U.'s):
 * the contexts the game made, and their devices. OpenAL mixes on a thread
 * of its own, so a game stopped in a present played on through a pause. A
 * pause ramps each context's listener gain down over FADE_MS and pauses
 * its device (ALC_SOFT_pause_device); the resume undoes that. The gain is
 * set on the pausing thread's own context (ALC_EXT_thread_local_context),
 * so the game's current one is left as it was; without that extension the
 * device is paused with no fade. */
#define AL_GAIN 0x100A
typedef char alc_bool;
static struct {
    void *ctx, *dev; /* ctx 0: free */
    float gain;
    int paused_by_us;
} al[MAX_DEVICES];

static void al_untrack(void *ctx, void *dev)
{
    pthread_mutex_lock(&dev_mu);
    for (int i = 0; i < MAX_DEVICES; i++)
        if (al[i].ctx && (al[i].ctx == ctx || al[i].dev == dev))
            al[i].ctx = al[i].dev = NULL;
    pthread_mutex_unlock(&dev_mu);
}

#define AL_LIB "libopenal.so.1"
static void *(*alc_create_next)(void *, const int *);
static void (*alc_destroy_next)(void *);
static alc_bool (*alc_close_next)(void *);

/* With no OpenAL loaded (a game that found these by RTLD_DEFAULT, which
 * finds the shim's), each fails as OpenAL's would. */
EXPORT void *alcCreateContext(void *dev, const int *attrs)
{
    void *(*next)(void *, const int *) = __atomic_load_n(&alc_create_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = find_in(AL_LIB, "alcCreateContext");
        if (!next)
            return NULL;
        __atomic_store_n(&alc_create_next, next, __ATOMIC_RELEASE);
    }
    void *ctx = next(dev, attrs);
    if (ctx && hb_fd >= 0) {
        pthread_mutex_lock(&dev_mu);
        int init_st = current_audio_initial_state();
        for (int i = 0; i < MAX_DEVICES; i++)
            if (!al[i].ctx) {
                al[i].ctx = ctx;
                al[i].dev = dev;
                al[i].gain = 1.0f;
                al[i].paused_by_us = (init_st == MUTED);
                break;
            }
        pthread_mutex_unlock(&dev_mu);
        if (init_st != PLAYING)
            oal_mute_new_ctx(ctx, dev);
    }
    return ctx;
}

EXPORT void alcDestroyContext(void *ctx)
{
    void (*next)(void *) = __atomic_load_n(&alc_destroy_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = find_in(AL_LIB, "alcDestroyContext");
        if (!next)
            return;
        __atomic_store_n(&alc_destroy_next, next, __ATOMIC_RELEASE);
    }
    next(ctx);
    al_untrack(ctx, NULL);
}

EXPORT alc_bool alcCloseDevice(void *dev)
{
    alc_bool (*next)(void *) = __atomic_load_n(&alc_close_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = find_in(AL_LIB, "alcCloseDevice");
        if (!next)
            return 0;
        __atomic_store_n(&alc_close_next, next, __ATOMIC_RELEASE);
    }
    alc_bool r = next(dev);
    if (r)
        al_untrack(NULL, dev); /* OpenAL Soft destroys any contexts left */
    return r;
}

static struct {
    alc_bool (*has_ext)(void *, const char *);
    void (*pause)(void *), (*resume)(void *);
    alc_bool (*set_ctx)(void *);
    void *(*get_ctx)(void);
    void (*gain)(int, float);
    void (*get_gain)(int, float *);
} oal;
static pthread_once_t oal_once = PTHREAD_ONCE_INIT;

/* The functions of the OpenAL that made the contexts: alc_create_next's
 * library, which may be a cart's own, loaded RTLD_LOCAL or under another
 * soname. Without them OpenAL plays on through the pause, as it did
 * before the shim paused it: never an abort. */
static void oal_init(void)
{
    void *create_fn = (void *)__atomic_load_n(&alc_create_next, __ATOMIC_ACQUIRE);
    void *(*proc)(void *, const char *) = beside(create_fn, "alcGetProcAddress");
    alc_bool (*has_ext)(void *, const char *) = beside(create_fn, "alcIsExtensionPresent");
    if (!proc || !has_ext)
        return;
    oal.pause = proc(NULL, "alcDevicePauseSOFT");
    oal.resume = proc(NULL, "alcDeviceResumeSOFT");
    if (has_ext(NULL, "ALC_EXT_thread_local_context")) {
        oal.set_ctx = proc(NULL, "alcSetThreadContext");
        oal.get_ctx = proc(NULL, "alcGetThreadContext");
        oal.gain = beside(create_fn, "alListenerf");
        oal.get_gain = beside(create_fn, "alGetListenerf");
    }
    oal.has_ext = has_ext;
}

/* ctx's listener gain, set (get 0) or read (get 1), on this thread alone.
 * A context another thread destroyed mid-fade can't be made this thread's,
 * and the call, made with none, would reach the game's current context:
 * it's left alone. */
static float al_gain(void *ctx, float g, int get)
{
    if (!oal.set_ctx || !oal.get_ctx || !oal.gain || !oal.get_gain)
        return 1.0f;
    void *was = oal.get_ctx();
    if (!oal.set_ctx(ctx))
        return get ? 1.0f : g;
    if (get)
        oal.get_gain(AL_GAIN, &g);
    else
        oal.gain(AL_GAIN, g);
    oal.set_ctx(was);
    return g;
}

static void oal_mute_new_ctx(void *ctx, void *dev)
{
    pthread_once(&oal_once, oal_init);
    if (!oal.has_ext)
        return;
    float orig_gain = al_gain(ctx, 0, 1);
    int can_pause = !live_stream && oal.pause &&
                    oal.has_ext(dev, "ALC_SOFT_pause_device") != 0;
    int st = PLAYING;
    pthread_mutex_lock(&dev_mu);
    st = current_audio_initial_state();
    for (int i = 0; i < MAX_DEVICES; i++) {
        if (al[i].ctx == ctx) {
            if (st != PLAYING) {
                al[i].gain = orig_gain;
                al[i].paused_by_us = (st == MUTED);
            } else {
                al[i].paused_by_us = 0;
            }
            break;
        }
    }
    pthread_mutex_unlock(&dev_mu);
    if (st != PLAYING) {
        al_gain(ctx, 0.0f, 0);
        if (st == MUTED && can_pause)
            oal.pause(dev);
    }
}

/* One fade's devices: SDL3's and OpenAL's, whose gain the shim can set. */
struct fade {
    int n3, nal;
    uint32_t id3[MAX_DEVICES];
    float full3[MAX_DEVICES];
    void *ctx[MAX_DEVICES], *dev[MAX_DEVICES];
    float fullal[MAX_DEVICES];
};

/* pause: the devices the game hasn't paused, at their gains (marked
 * paused by us, but for a quit, which pauses nothing); else those marked. */
static void sdl3_begin(struct fade *f, int pause, int quit)
{
    sdl3_ensure_init();
    if (!__atomic_load_n(&sdl3.set_gain, __ATOMIC_ACQUIRE))
        return;
    pthread_mutex_lock(&dev_mu);
    for (int i = 0; i < MAX_DEVICES; i++) {
        if (!dev3[i].id)
            continue;
        if (pause) {
            if (dev3[i].paused_by_us)
                continue; /* already muted on open during this pause */
            int playing = !sdl3.paused(dev3[i].id);
            dev3[i].paused_by_us = playing && !quit;
            if (!playing)
                continue;
            dev3[i].gain = sdl3.get_gain(dev3[i].id);
        } else if (!dev3[i].paused_by_us) {
            continue;
        } else {
            dev3[i].paused_by_us = 0;
        }
        f->id3[f->n3] = dev3[i].id;
        f->full3[f->n3++] = dev3[i].gain < 0 ? 1.0f : dev3[i].gain;
    }
    pthread_mutex_unlock(&dev_mu);
}

/* The contexts are taken under dev_mu and OpenAL is asked about them
 * outside it: OpenAL's calls take its own lock, which OpenAL Soft's SDL2
 * backend holds as it opens a device through SDL's, the shim's hooks, which
 * take dev_mu. fade_mu keeps the pausing threads to one at a time. */
static void al_begin(struct fade *f, int pause, int quit, int live)
{
    void *ctx[MAX_DEVICES], *dev[MAX_DEVICES];
    int n = 0;
    pthread_mutex_lock(&dev_mu);
    for (int i = 0; i < MAX_DEVICES; i++)
        if (al[i].ctx && (pause ? !al[i].paused_by_us : al[i].paused_by_us))
            ctx[n] = al[i].ctx, dev[n++] = al[i].dev;
    pthread_mutex_unlock(&dev_mu);
    if (!n)
        return;
    pthread_once(&oal_once, oal_init);
    if (!oal.has_ext || (!quit && !live && (!oal.pause || !oal.resume)))
        return;
    int can[MAX_DEVICES] = {0};
    float gain[MAX_DEVICES] = {0};
    for (int k = 0; pause && k < n; k++) {
        can[k] = quit || live || oal.has_ext(dev[k], "ALC_SOFT_pause_device") != 0; /* a quit/live fade pauses nothing */
        gain[k] = can[k] ? al_gain(ctx[k], 0, 1) : 1.0f;
    }
    pthread_mutex_lock(&dev_mu);
    for (int k = 0; k < n; k++)
        for (int i = 0; i < MAX_DEVICES; i++) {
            if (al[i].ctx != ctx[k])
                continue; /* gone meanwhile: nothing to pause */
            if (pause)
                al[i].paused_by_us = can[k] && !quit, al[i].gain = gain[k];
            if (al[i].paused_by_us || (quit && can[k])) {
                f->ctx[f->nal] = al[i].ctx, f->dev[f->nal] = al[i].dev;
                f->fullal[f->nal++] = al[i].gain;
                if (!pause)
                    al[i].paused_by_us = 0;
            }
            break;
        }
    pthread_mutex_unlock(&dev_mu);
}

/* f's devices paused (or resumed), each once, though contexts share one. */
static void al_devices(struct fade *f, int pause)
{
    for (int i = 0; i < f->nal; i++) {
        int seen = 0;
        for (int k = 0; k < i && !seen; k++)
            seen = f->dev[k] == f->dev[i];
        if (!seen)
            (pause ? oal.pause : oal.resume)(f->dev[i]);
    }
}

/* FADE_PAUSE: gain down, then paused; FADE_RESUME: resumed, then gain up;
 * FADE_RESUME_QUIET (a paused game let go for a quit): resumed, the gain
 * left down; FADE_QUIT (a quit while it plays): gain down, nothing paused;
 * FADE_LIVE_PAUSE / FADE_LIVE_RESUME: live-stream Home menu fade without
 * pausing audio devices. Over FADE_MS. */
enum { FADE_PAUSE, FADE_RESUME, FADE_RESUME_QUIET, FADE_QUIT, FADE_LIVE_PAUSE, FADE_LIVE_RESUME };
static void fade(int mode)
{
    int pause = mode == FADE_PAUSE || mode == FADE_QUIT || mode == FADE_LIVE_PAUSE;
    int live = mode == FADE_LIVE_PAUSE || mode == FADE_LIVE_RESUME || (live_stream && mode == FADE_RESUME_QUIET);
    struct fade f = {0};
    sdl3_begin(&f, pause, mode == FADE_QUIT);
    al_begin(&f, pause, mode == FADE_QUIT, live);
    if (!f.n3 && !f.nal)
        return;
    if (!pause) {
        if (!live) {
            for (int i = 0; i < f.n3; i++)
                sdl3.resume(f.id3[i]);
            al_devices(&f, 0);
        }
        if (mode == FADE_RESUME_QUIET)
            return;
    }
    for (int step = 1; step <= 4; step++) {
        float k = pause ? 1.0f - step / 4.0f : step / 4.0f;
        for (int i = 0; i < f.n3; i++)
            sdl3.set_gain(f.id3[i], f.full3[i] * k);
        for (int i = 0; i < f.nal; i++)
            al_gain(f.ctx[i], f.fullal[i] * k, 0);
        usleep(FADE_MS * 1000 / 4);
    }
    if (mode == FADE_PAUSE)
        for (int i = 0; i < f.n3; i++)
            sdl3.pause(f.id3[i]);
    /* OpenAL takes a gain at its next mix, ~21 ms apart: one more, so the
     * silence is mixed before the device stops, or the game tears it down. */
    if (pause && f.nal)
        usleep(FADE_MS * 1000 / 2);
    if (mode == FADE_PAUSE)
        al_devices(&f, 1);
}

/* A game may present on one thread and pump SDL's events on another, and
 * each stops in the pause: the first in fades the sound out, the last out
 * fades it in. (A second fade out would take the faded gain for the
 * game's, and its resume bring back silence.) Under fade_mu, held through
 * a fade, so a resume waits for a fade out under way. */
static pthread_mutex_t fade_mu = PTHREAD_MUTEX_INITIALIZER;
static int fade_holders;

/* The sound faded out at a pause, in at the resume. Let go for a quit, the
 * devices play on but silent: nothing heard behind the Home menu while the
 * game saves, and a game that waits for its sound to drain still can. */
static void audio_pause(int pause, int quit)
{
    pthread_mutex_lock(&fade_mu);
    if (pause ? fade_holders++ > 0 : --fade_holders > 0) {
        pthread_mutex_unlock(&fade_mu);
        return;
    }
    if (!pause && !quit) {
        /* A Q since the game was let go: audio_quit, finding this pause's
         * fade held, leaves the silence to it. */
        pthread_mutex_lock(&mu);
        quit = quitting;
        pthread_mutex_unlock(&mu);
    }
    cm_pulse_pause(pause, quit);
    pthread_mutex_lock(&dev_mu);
    if (pause)
        audio_paused_active = 1;
    else if (quit) {
        audio_paused_active = 0;
        audio_quitting_active = 1;
    } else {
        audio_paused_active = 0;
    }
    pthread_mutex_unlock(&dev_mu);
    int fmode = live_stream ? (pause ? FADE_LIVE_PAUSE : quit ? FADE_RESUME_QUIET : FADE_LIVE_RESUME)
                            : (pause ? FADE_PAUSE : quit ? FADE_RESUME_QUIET : FADE_RESUME);
    fade(fmode);
    pthread_mutex_lock(&dev_mu);
    for (int i = 0; i < MAX_DEVICES; i++) {
        struct device *d = &devices[i];
        if (!d->cb && !d->queued)
            continue;
        if (pause) {
            int want = PLAYING;
            if (!atomic_compare_exchange_strong(&d->state, &want, FADING_OUT)) {
                want = FADING_IN; /* resumed and paused before a callback */
                atomic_compare_exchange_strong(&d->state, &want, MUTED);
            }
        } else if (quit) {
            int want = FADING_OUT; /* paused and let go before a callback ramped it */
            if (!atomic_compare_exchange_strong(&d->state, &want, FADING_QUIET))
                atomic_store(&d->state, QUIET);
        } else {
            int want = MUTED;
            if (!atomic_compare_exchange_strong(&d->state, &want, FADING_IN)) {
                want = FADING_OUT; /* paused and resumed before a callback */
                atomic_compare_exchange_strong(&d->state, &want, PLAYING);
            }
        }
    }
    pthread_mutex_unlock(&dev_mu);
    pthread_mutex_unlock(&fade_mu);
}

/* A quit while the game plays (a restart or the dev tool's quit, which
 * close a GLFW game's window; an SDL game's SIGTERM): its sound faded out
 * at once and left silent, as a paused game's is. The game is about to
 * close its audio, and a sound cut off mid-wave is a click: Defold's
 * engine deletes its OpenAL sources as it goes, at full level, some 0.1 s
 * after its window is closed. The devices play on, silent, so a game that
 * waits for its sound to drain still can. On the control thread, as the
 * Q comes; a pause under way does it as it lets go (audio_pause). */
static void audio_quit(void)
{
    pthread_mutex_lock(&fade_mu);
    if (fade_holders == 0) {
        cm_pulse_pause(0, 1);
        pthread_mutex_lock(&dev_mu);
        audio_quitting_active = 1;
        for (int i = 0; i < MAX_DEVICES; i++) {
            struct device *d = &devices[i];
            int want = PLAYING;
            if ((d->cb || d->queued) && !atomic_compare_exchange_strong(&d->state, &want, FADING_QUIET)) {
                want = FADING_IN;
                atomic_compare_exchange_strong(&d->state, &want, FADING_QUIET);
            }
        }
        pthread_mutex_unlock(&dev_mu);
        fade(FADE_QUIT);
    }
    pthread_mutex_unlock(&fade_mu);
}

/* ── the pause ─────────────────────────────────────────────────────────── */

#define SDL_QUIT_EVENT 0x100

static void pause_here(void)
{
    void (*pump)(void) = __atomic_load_n(&SDL_PumpEvents_next, __ATOMIC_ACQUIRE);
    if (!pump)
        pump = sdl_find("SDL_PumpEvents");
    /* SDL2 returns SDL_bool (int 0/1); SDL3 returns C99 _Bool (low byte only,
     * upper register bytes undefined). Mask & 0xff to handle both ABIs. */
    uint64_t (*has_event)(uint32_t) = sdl_find("SDL_HasEvent");
    pthread_mutex_lock(&mu);
    while (resuming || (stopped > 0 && active_pause_seq != pause_seq))
        pthread_cond_wait(&cv, &mu);
    if (!pause_wanted || quitting) {
        if (!pause_wanted)
            notice_left = -1;
        pthread_mutex_unlock(&mu);
        return;
    }
    unsigned seq = pause_seq;
    int first = stopped++ == 0;
    if (first) {
        active_pause_seq = seq;
        raw_pause_start = raw_ns();
        atomic_store(&raw_clock_state, RAW_FROZEN | (raw_pause_start - raw_pause_total));
        pause_beat_us = now_us();
    }
    if (notice_left < 0)
        notice_left = 0; /* stopped in a pump: no notice, but the pause shows (couchmix_pause_state) */
    if (first) {
        pthread_mutex_unlock(&mu);
        beat('S', atomic_load(&frame), now_us());
        audio_pause(1, 0);
        pthread_mutex_lock(&mu);
    }
    while (pause_wanted && !quitting && pause_seq == seq) {
        struct timespec until;
        host_clock(CLOCK_MONOTONIC, &until);
        until.tv_nsec += 100 * 1000000L;
        if (until.tv_nsec >= 1000000000L)
            until.tv_sec++, until.tv_nsec -= 1000000000L;
        pthread_cond_timedwait(&cv, &mu, &until);
        if (!pause_wanted || quitting || pause_seq != seq || pumper)
            continue;
        pumper = 1;
        pthread_mutex_unlock(&mu);
        if (pump)
            pump();
        /* SIGTERM to a paused SDL game: SDL's handler queues SDL_QUIT,
         * which the game can only see once it's let go. */
        int sdl_quit = has_event && (has_event(SDL_QUIT_EVENT) & 0xff) != 0;
        uint64_t now = now_us();
        if (!sdl_quit && now > pause_beat_us && now - pause_beat_us >= 500000) {
            pause_beat_us = now;
            beat('P', atomic_load(&frame), now);
        }
        pthread_mutex_lock(&mu);
        pumper = 0;
        if (sdl_quit) {
            quitting = 1;
            pthread_cond_broadcast(&cv);
            break;
        }
    }
    int quit = quitting;
    if (--stopped > 0) {
        while ((int)(seq - done_seq) > 0)
            pthread_cond_wait(&cv, &mu);
        pthread_mutex_unlock(&mu);
        return;
    }
    uint64_t end = raw_ns();
    if (raw_pause_start && end > raw_pause_start)
        raw_pause_total += end - raw_pause_start;
    atomic_store(&raw_clock_state, raw_pause_total);
    notice_left = -1;
    resumes += !quit;
    resuming = 1;
    pthread_mutex_unlock(&mu);
    if (pump)
        pump();
    audio_pause(0, quit);
    if (!quit)
        beat('R', atomic_load(&frame), now_us());
    pthread_mutex_lock(&mu);
    resuming = 0;
    done_seq = seq;
    pthread_cond_broadcast(&cv);
    pthread_mutex_unlock(&mu);
}

/* The pause notice, for a game that wants to know of a pause: to save, to
 * show its own menu when it's back (Defold's couchmix extension, which
 * finds these with dlsym; a game links nothing of ours). Asked with
 * couchmix_pause_notice(1), the present that sees an S lets the game go on
 * for one frame more, and the next one stops it, so S still goes out
 * within a frame; more than 1 is taken as 1, and 0 (as it starts) stops it
 * at the next present again. Stopped on a still screen, in SDL's event
 * pump, it has no notice. -> 1, or 0 where the console can't pause the
 * game (no COUCHMIX_CONTROL_FD). */
EXPORT int couchmix_pause_notice(int frames)
{
    pthread_mutex_lock(&mu);
    notice_frames = frames > 0;
    pthread_mutex_unlock(&mu);
    return ctl_fd >= 0;
}

/* (resumes << 1) | paused: paused is 1 from the present that sees an S
 * (or the pump that stops on one) until the game is let go, so in a notice
 * frame, and while it's stopped; resumes counts the pauses it was let go
 * from, but for a quit. A game polls it each frame: paused says a pause is
 * coming; a new count, that one came and went (with no notice: on a still
 * screen, or before the game asked); paused gone with the count the same,
 * that the pause ended with no resume counted (a Resume that came before
 * the pause stopped it, or a quit, before or after the stop, which closes
 * the window or sends SIGTERM next). */
EXPORT unsigned couchmix_pause_state(void)
{
    pthread_mutex_lock(&mu);
    unsigned st = resumes << 1 | (live_stream ? (live_paused && !quitting) : (pause_wanted && !quitting && notice_left >= 0));
    pthread_mutex_unlock(&mu);
    return st;
}

static void presented(void)
{
    if (!atomic_load(&have_presenting_thread)) {
        pthread_mutex_lock(&mu);
        if (!atomic_load(&have_presenting_thread)) {
            presenting_thread = pthread_self();
            atomic_store(&have_presenting_thread, 1);
        }
        pthread_mutex_unlock(&mu);
    }
    if (atomic_load(&hb_fd) < 0)
        return;
    if (!atomic_load(&started)) {
        pthread_mutex_lock(&mu);
        if (!atomic_load(&started)) {
            char line[80];
            int n = snprintf(line, sizeof line, "I 1 %lld %llu\n", save_max, (unsigned long long)now_us());
            send_line(line, n);
            if (ctl_fd >= 0) {
                pthread_t t;
                pthread_attr_t at;
                pthread_attr_init(&at);
                pthread_attr_setdetachstate(&at, PTHREAD_CREATE_DETACHED);
                pthread_create(&t, &at, control, NULL);
                pthread_attr_destroy(&at);
            }
            uint64_t f = atomic_fetch_add(&frame, 1) + 1;
            beat('F', f, now_us());
            atomic_store(&started, 1);
            pthread_mutex_unlock(&mu);
            if (live_stream)
                return;
        } else {
            pthread_mutex_unlock(&mu);
            goto emit_subsequent;
        }
    } else {
    emit_subsequent:
        {
            uint64_t f = atomic_fetch_add(&frame, 1) + 1;
            if (live_stream) {
                uint64_t now = now_us();
                int emit_f = 0, emit_p = 0;
                pthread_mutex_lock(&mu);
                if (live_paused && !quitting) {
                    if (now > pause_beat_us && now - pause_beat_us >= 500000) {
                        pause_beat_us = now;
                        emit_p = 1;
                    }
                } else {
                    emit_f = 1;
                }
                pthread_mutex_unlock(&mu);
                if (emit_p)
                    beat('P', f, now);
                else if (emit_f)
                    beat('F', f, now);
                return;
            }
            beat('F', f, now_us());
        }
    }
    pthread_mutex_lock(&mu);
    int p = pause_wanted && !quitting;
    if (!p)
        notice_left = -1;
    else if (notice_left < 0)
        notice_left = notice_frames; /* the pause's first present: its notice, if the game asked */
    int notice = p && notice_left > 0;
    if (notice)
        notice_left--;
    pthread_mutex_unlock(&mu);
    if (p && !notice)
        pause_here();
}

/* ── the presents ──────────────────────────────────────────────────────── */

/* Each passes the call on and returns what it returned: SDL2's void and
 * SDL3's bool both come back in the return register. */
static unsigned int (*eglSwapBuffers_next)(void *, void *);

#define PRESENT(ret, name, params, args)                                                                          \
    EXPORT ret name params                                                                                       \
    {                                                                                                            \
        ret (*next) params = __atomic_load_n(&name##_next, __ATOMIC_ACQUIRE);                                    \
        if (!next) {                                                                                             \
            next = real(#name);                                                                                  \
            __atomic_store_n(&name##_next, next, __ATOMIC_RELEASE);                                              \
        }                                                                                                        \
        depth++;                                                                                                 \
        ret r = next args;                                                                                       \
        if (--depth == 0)                                                                                        \
            presented();                                                                                         \
        return r;                                                                                                \
    }

PRESENT(unsigned int, eglSwapBuffers, (void *dpy, void *surface), (dpy, surface))
PRESENT(int, SDL_GL_SwapWindow, (void *window), (window))
PRESENT(int, SDL_RenderPresent, (void *renderer), (renderer))
PRESENT(int, SDL_UpdateWindowSurface, (void *window), (window))
PRESENT(int, SDL_UpdateWindowSurfaceRects, (void *window, const void *rects, int n), (window, rects, n))

/* ── driver shader/pipeline cache ownership (COUCHMIX_HIDE_SHADER_CACHE) ─ */

/* Mesa already keeps a bounded, profile-shared disk cache in /var/cache/mesa.
 * Engines that register EGL_ANDROID_blob_cache hijack Mesa's disk cache into
 * /save, and GLES3 engines that serialize GL_NUM_PROGRAM_BINARY_FORMATS
 * duplicate Mesa's compiled shaders into /save as well. Both count against
 * save.max_bytes, trigger flash fsync storms, duplicate caches across
 * profiles, and falsely mark games as having saves. With
 * COUCHMIX_HIDE_SHADER_CACHE=1, hide those export surfaces so Mesa keeps the
 * cache in /var/cache/mesa transparently for every engine. */
#define EGL_EXTENSIONS 0x3055
#define GL_EXTENSIONS 0x1F03
#define GL_NUM_EXTENSIONS 0x821D
#define GL_NUM_PROGRAM_BINARY_FORMATS 0x87FE
#define GL_PROGRAM_BINARY_FORMATS 0x87FF

typedef void (*egl_proc)(void);
typedef egl_proc (*egl_get_proc_fn)(const char *);
typedef const char *(*egl_query_string_fn)(void *, int);
typedef void (*egl_set_blob_cache_fn)(void *, const void *, const void *);
typedef void (*gl_get_integerv_fn)(unsigned int, int *);
typedef const unsigned char *(*gl_get_string_fn)(unsigned int);
typedef const unsigned char *(*gl_get_stringi_fn)(unsigned int, unsigned int);

static _Atomic(void *) egl_get_proc_next;
static _Atomic(void *) egl_query_string_next;
static _Atomic(void *) egl_set_blob_cache_next;
static _Atomic(void *) gl_get_integerv_next;
static _Atomic(void *) gl_get_string_next;
static _Atomic(void *) gl_get_stringi_next;
static __thread int in_egl_proc;

static const char *const HIDDEN_EGL_EXTS[] = {"EGL_ANDROID_blob_cache", NULL};
static const char *const HIDDEN_GL_EXTS[] = {
    "GL_ARB_get_program_binary",
    "GL_OES_get_program_binary",
    NULL,
};

static int ext_token_hidden(const char *tok, size_t len, const char *const *hidden)
{
    for (size_t i = 0; hidden[i]; i++) {
        if (strlen(hidden[i]) == len && memcmp(tok, hidden[i], len) == 0)
            return 1;
    }
    return 0;
}

static int ext_string_has_hidden(const char *s, const char *const *hidden)
{
    const char *p = s;
    while (*p) {
        while (*p == ' ')
            p++;
        const char *start = p;
        while (*p && *p != ' ')
            p++;
        if (p > start && ext_token_hidden(start, (size_t)(p - start), hidden))
            return 1;
    }
    return 0;
}

struct ext_filter_entry {
    char *orig;
    char *filtered;
    const char *const *hidden;
    struct ext_filter_entry *next;
};
static struct ext_filter_entry *ext_filter_cache;
static unsigned ext_filter_count;
static pthread_mutex_t ext_filter_mu = PTHREAD_MUTEX_INITIALIZER;

static const char *filter_ext_string(const char *raw, const char *const *hidden)
{
    if (!raw || !*raw || !ext_string_has_hidden(raw, hidden))
        return raw;
    int saved_errno = errno;
    pthread_mutex_lock(&ext_filter_mu);
    for (struct ext_filter_entry *e = ext_filter_cache; e; e = e->next) {
        if (e->hidden == hidden && strcmp(e->orig, raw) == 0) {
            const char *res = e->filtered;
            pthread_mutex_unlock(&ext_filter_mu);
            errno = saved_errno;
            return res;
        }
    }
    if (ext_filter_count >= 64) {
        pthread_mutex_unlock(&ext_filter_mu);
        errno = saved_errno;
        return raw;
    }
    size_t raw_len = strlen(raw);
    char *orig = malloc(raw_len + 1);
    char *out = malloc(raw_len + 1);
    struct ext_filter_entry *entry = malloc(sizeof *entry);
    if (!orig || !out || !entry) {
        free(orig);
        free(out);
        free(entry);
        pthread_mutex_unlock(&ext_filter_mu);
        errno = saved_errno;
        return raw;
    }
    memcpy(orig, raw, raw_len + 1);
    size_t pos = 0;
    const char *p = raw;
    while (*p) {
        while (*p == ' ')
            p++;
        const char *start = p;
        while (*p && *p != ' ')
            p++;
        size_t len = (size_t)(p - start);
        if (!len || ext_token_hidden(start, len, hidden))
            continue;
        if (pos > 0)
            out[pos++] = ' ';
        memcpy(out + pos, start, len);
        pos += len;
    }
    out[pos] = '\0';
    entry->orig = orig;
    entry->filtered = out;
    entry->hidden = hidden;
    entry->next = ext_filter_cache;
    ext_filter_cache = entry;
    ext_filter_count++;
    pthread_mutex_unlock(&ext_filter_mu);
    errno = saved_errno;
    return out;
}

static void cache_ptr_once(_Atomic(void *) *slot, void *p, void *self)
{
    if (!p || p == self)
        return;
    void *expected = NULL;
    atomic_compare_exchange_strong(slot, &expected, p);
}

EXPORT egl_proc eglGetProcAddress(const char *procname);
EXPORT const char *eglQueryString(void *dpy, int name);
EXPORT void eglSetBlobCacheFuncsANDROID(void *dpy, const void *set, const void *get);
EXPORT void glGetIntegerv(unsigned int pname, int *data);
EXPORT const unsigned char *glGetString(unsigned int name);
EXPORT const unsigned char *glGetStringi(unsigned int name, unsigned int index);

static void *egl_find_symbol(const char *name, void *self)
{
    void *p = get_libc_dlsym()(RTLD_NEXT, name);
    if (p && p != self)
        return p;
    void *anchors[] = {
        atomic_load(&egl_get_proc_next),
        atomic_load(&egl_query_string_next),
        (void *)__atomic_load_n(&eglSwapBuffers_next, __ATOMIC_ACQUIRE),
    };
    for (size_t i = 0; i < sizeof anchors / sizeof anchors[0]; i++) {
        if (anchors[i] && (p = beside(anchors[i], name)) && p != self)
            return p;
    }
    p = find_in("libEGL.so.1", name);
    if (p && p != self)
        return p;
    p = find_in("libEGL.so", name);
    if (p && p != self)
        return p;
    return NULL;
}

static egl_get_proc_fn resolve_egl_get_proc(void)
{
    void *p = atomic_load(&egl_get_proc_next);
    if (!p) {
        p = egl_find_symbol("eglGetProcAddress", (void *)eglGetProcAddress);
        cache_ptr_once(&egl_get_proc_next, p, (void *)eglGetProcAddress);
    }
    return (egl_get_proc_fn)p;
}

static void *gl_find_symbol(const char *name, void *self)
{
    void *p = get_libc_dlsym()(RTLD_NEXT, name);
    if (p && p != self)
        return p;
    void *anchors[] = {
        atomic_load(&gl_get_integerv_next),
        atomic_load(&gl_get_string_next),
        atomic_load(&gl_get_stringi_next),
    };
    for (size_t i = 0; i < sizeof anchors / sizeof anchors[0]; i++) {
        if (anchors[i] && (p = beside(anchors[i], name)) && p != self)
            return p;
    }
    p = find_in("libGLESv2.so.2", name);
    if (p && p != self)
        return p;
    p = find_in("libGL.so.1", name);
    if (p && p != self)
        return p;
    egl_get_proc_fn gpa = resolve_egl_get_proc();
    if (gpa) {
        in_egl_proc++;
        p = (void *)gpa(name);
        in_egl_proc--;
        if (p && p != self)
            return p;
    }
    return NULL;
}

static egl_query_string_fn resolve_egl_query_string(void)
{
    void *p = atomic_load(&egl_query_string_next);
    if (!p) {
        p = egl_find_symbol("eglQueryString", (void *)eglQueryString);
        if (!p) {
            egl_get_proc_fn gpa = resolve_egl_get_proc();
            if (gpa) {
                in_egl_proc++;
                p = (void *)gpa("eglQueryString");
                in_egl_proc--;
            }
        }
        cache_ptr_once(&egl_query_string_next, p, (void *)eglQueryString);
    }
    return (egl_query_string_fn)p;
}

static gl_get_integerv_fn resolve_gl_get_integerv(void)
{
    void *p = atomic_load(&gl_get_integerv_next);
    if (!p) {
        p = gl_find_symbol("glGetIntegerv", (void *)glGetIntegerv);
        cache_ptr_once(&gl_get_integerv_next, p, (void *)glGetIntegerv);
    }
    return (gl_get_integerv_fn)p;
}

static gl_get_string_fn resolve_gl_get_string(void)
{
    void *p = atomic_load(&gl_get_string_next);
    if (!p) {
        p = gl_find_symbol("glGetString", (void *)glGetString);
        cache_ptr_once(&gl_get_string_next, p, (void *)glGetString);
    }
    return (gl_get_string_fn)p;
}

static gl_get_stringi_fn resolve_gl_get_stringi(void)
{
    void *p = atomic_load(&gl_get_stringi_next);
    if (!p) {
        p = gl_find_symbol("glGetStringi", (void *)glGetStringi);
        cache_ptr_once(&gl_get_stringi_next, p, (void *)glGetStringi);
    }
    return (gl_get_stringi_fn)p;
}

EXPORT egl_proc eglGetProcAddress(const char *procname)
{
    egl_get_proc_fn next = resolve_egl_get_proc();
    if (!next) {
        fprintf(stderr, "couchmix-shim: no eglGetProcAddress to pass the call on to\n");
        abort();
    }
    if (!procname)
        return next(procname);
    if (hide_shader_cache && strcmp(procname, "eglSetBlobCacheFuncsANDROID") == 0)
        return NULL;
    in_egl_proc++;
    egl_proc r = next(procname);
    in_egl_proc--;
    if (!r)
        return NULL;
    if (strcmp(procname, "eglGetProcAddress") == 0)
        return (egl_proc)eglGetProcAddress;
    if (strcmp(procname, "eglSwapBuffers") == 0) {
        if ((void *)r != (void *)eglSwapBuffers) {
            unsigned int (*expected)(void *, void *) = NULL;
            __atomic_compare_exchange_n(&eglSwapBuffers_next, &expected,
                                        (unsigned int (*)(void *, void *))r, 0,
                                        __ATOMIC_RELEASE, __ATOMIC_ACQUIRE);
        }
        return (egl_proc)eglSwapBuffers;
    }
    if (hide_shader_cache) {
        if (strcmp(procname, "eglQueryString") == 0) {
            cache_ptr_once(&egl_query_string_next, (void *)r, (void *)eglQueryString);
            return (egl_proc)eglQueryString;
        }
        if (strcmp(procname, "glGetIntegerv") == 0) {
            cache_ptr_once(&gl_get_integerv_next, (void *)r, (void *)glGetIntegerv);
            return (egl_proc)glGetIntegerv;
        }
        if (strcmp(procname, "glGetString") == 0) {
            cache_ptr_once(&gl_get_string_next, (void *)r, (void *)glGetString);
            return (egl_proc)glGetString;
        }
        if (strcmp(procname, "glGetStringi") == 0) {
            cache_ptr_once(&gl_get_stringi_next, (void *)r, (void *)glGetStringi);
            return (egl_proc)glGetStringi;
        }
    }
    return r;
}

EXPORT const char *eglQueryString(void *dpy, int name)
{
    egl_query_string_fn next = resolve_egl_query_string();
    if (!next) {
        fprintf(stderr, "couchmix-shim: no eglQueryString to pass the call on to\n");
        abort();
    }
    const char *raw = next(dpy, name);
    if (!hide_shader_cache || name != EGL_EXTENSIONS || !raw)
        return raw;
    return filter_ext_string(raw, HIDDEN_EGL_EXTS);
}

EXPORT void eglSetBlobCacheFuncsANDROID(void *dpy, const void *set, const void *get)
{
    if (hide_shader_cache)
        return;
    void *p = atomic_load(&egl_set_blob_cache_next);
    if (!p) {
        p = egl_find_symbol("eglSetBlobCacheFuncsANDROID", (void *)eglSetBlobCacheFuncsANDROID);
        if (!p) {
            egl_get_proc_fn gpa = resolve_egl_get_proc();
            if (gpa) {
                in_egl_proc++;
                p = (void *)gpa("eglSetBlobCacheFuncsANDROID");
                in_egl_proc--;
            }
        }
        cache_ptr_once(&egl_set_blob_cache_next, p, (void *)eglSetBlobCacheFuncsANDROID);
    }
    if (p)
        ((egl_set_blob_cache_fn)p)(dpy, set, get);
}

EXPORT void glGetIntegerv(unsigned int pname, int *data)
{
    gl_get_integerv_fn next = resolve_gl_get_integerv();
    if (!next) {
        fprintf(stderr, "couchmix-shim: no glGetIntegerv to pass the call on to\n");
        abort();
    }
    if (hide_shader_cache && pname == GL_PROGRAM_BINARY_FORMATS)
        return;
    next(pname, data);
    if (!hide_shader_cache || !data)
        return;
    if (pname == GL_NUM_PROGRAM_BINARY_FORMATS) {
        *data = 0;
        return;
    }
    if (pname == GL_NUM_EXTENSIONS && *data > 0) {
        gl_get_stringi_fn stringi = resolve_gl_get_stringi();
        if (!stringi)
            return;
        int hidden = 0;
        int total = *data;
        for (int i = 0; i < total; i++) {
            const char *ext = (const char *)stringi(GL_EXTENSIONS, (unsigned int)i);
            if (ext && ext_token_hidden(ext, strlen(ext), HIDDEN_GL_EXTS))
                hidden++;
        }
        *data = total - hidden;
    }
}

EXPORT const unsigned char *glGetString(unsigned int name)
{
    gl_get_string_fn next = resolve_gl_get_string();
    if (!next) {
        fprintf(stderr, "couchmix-shim: no glGetString to pass the call on to\n");
        abort();
    }
    const unsigned char *raw = next(name);
    if (!hide_shader_cache || name != GL_EXTENSIONS || !raw)
        return raw;
    return (const unsigned char *)filter_ext_string((const char *)raw, HIDDEN_GL_EXTS);
}

EXPORT const unsigned char *glGetStringi(unsigned int name, unsigned int index)
{
    gl_get_stringi_fn next = resolve_gl_get_stringi();
    if (!next) {
        fprintf(stderr, "couchmix-shim: no glGetStringi to pass the call on to\n");
        abort();
    }
    if (!hide_shader_cache || name != GL_EXTENSIONS)
        return next(name, index);
    gl_get_integerv_fn get_int = resolve_gl_get_integerv();
    if (!get_int)
        return next(name, index);
    int total = 0;
    get_int(GL_NUM_EXTENSIONS, &total);
    if (total <= 0)
        return next(name, index);
    unsigned int visible = 0;
    for (int i = 0; i < total; i++) {
        const unsigned char *ext = next(GL_EXTENSIONS, (unsigned int)i);
        if (!ext)
            return NULL;
        if (ext_token_hidden((const char *)ext, strlen((const char *)ext), HIDDEN_GL_EXTS))
            continue;
        if (visible == index)
            return ext;
        visible++;
    }
    return next(GL_EXTENSIONS, (unsigned int)total);
}

static void *shader_cache_dlsym(void *p, const char *name)
{
    if (strcmp(name, "eglGetProcAddress") == 0) {
        if (p == (void *)eglGetProcAddress)
            return p;
        cache_ptr_once(&egl_get_proc_next, p, (void *)eglGetProcAddress);
        return (void *)eglGetProcAddress;
    }
    if (!hide_shader_cache)
        return p;
    if (strcmp(name, "eglQueryString") == 0) {
        if (p == (void *)eglQueryString)
            return p;
        cache_ptr_once(&egl_query_string_next, p, (void *)eglQueryString);
        return (void *)eglQueryString;
    }
    if (strcmp(name, "glGetIntegerv") == 0) {
        if (p == (void *)glGetIntegerv)
            return p;
        cache_ptr_once(&gl_get_integerv_next, p, (void *)glGetIntegerv);
        return (void *)glGetIntegerv;
    }
    if (strcmp(name, "glGetString") == 0) {
        if (p == (void *)glGetString)
            return p;
        cache_ptr_once(&gl_get_string_next, p, (void *)glGetString);
        return (void *)glGetString;
    }
    if (strcmp(name, "glGetStringi") == 0) {
        if (p == (void *)glGetStringi)
            return p;
        cache_ptr_once(&gl_get_stringi_next, p, (void *)glGetStringi);
        return (void *)glGetStringi;
    }
    return p;
}

/* Both Wayland buffer creation and Vulkan presentation report dimensions.
 * Keeping their deduplication shared lets a known swapchain correct an
 * earlier cursor buffer notice without manufacturing another frame. */
static uint64_t drawn;
static pthread_mutex_t drawn_mu = PTHREAD_MUTEX_INITIALIZER;
/* Once a tracked swapchain presents, its dimensions outrank incidental
 * Wayland buffers, including cursor buffers created while paused. */
static _Atomic int vk_drawn;

static void report_drawn(uint32_t w, uint32_t h, int vulkan)
{
    if (hb_fd < 0 || !w || !h)
        return;
    pthread_mutex_lock(&drawn_mu);
    uint64_t wh = (uint64_t)w << 32 | h;
    /* Recheck priority while serializing notices: a Wayland callback
     * already in flight must not overwrite a newer Vulkan notice. */
    if ((vulkan || !atomic_load(&vk_drawn)) && drawn != wh) {
        drawn = wh;
        char line[64];
        int n = snprintf(line, sizeof line, "D %u %u %llu\n", w, h, (unsigned long long)now_us());
        send_line(line, n);
    }
    pthread_mutex_unlock(&drawn_mu);
}

/* Vulkan's public loader entrypoints. No Vulkan headers or link needed:
 * calls pass through untouched; only swapchain extents are inspected.
 * A function from vkGetDeviceProcAddr may only serve that device and its
 * children, so it must never become a process-wide "next" pointer. The
 * system loader's exported trampolines already dispatch by queue/device,
 * through the enabled layers and the right driver. Use them for both a
 * linked call (Defold) and a proc-address call (Godot).
 *
 * This path supports the normal libvulkan.so.1 loader, not a private ICD
 * called directly. In particular, dlsym on a layer/ICD's similarly named
 * exports must pass through: redirecting the loader's own layer lookup
 * back to itself would recurse. */
typedef void (*vk_proc)(void);
typedef vk_proc (*vk_get_proc)(void *, const char *);
/* Vulkan's 64-bit ABI: enums/flags are 32-bit, non-dispatchable handles
 * occupy 64 bits. These are the complete public structure layouts, so
 * pNext and fields we do not use still reach the loader unchanged. */
struct vk_swapchain_info {
    uint32_t type;
    const void *next;
    uint32_t flags;
    uint64_t surface;
    uint32_t min_images;
    int32_t format, color_space;
    struct { uint32_t width, height; } extent;
    uint32_t layers, usage;
    int32_t sharing_mode;
    uint32_t queue_count;
    const uint32_t *queues;
    uint32_t transform, composite_alpha;
    int32_t present_mode;
    uint32_t clipped;
    uint64_t old_swapchain;
};
struct vk_present_info {
    uint32_t type;
    const void *next;
    uint32_t wait_count;
    const uint64_t *waits;
    uint32_t swapchain_count;
    const uint64_t *swapchains;
    const uint32_t *indices;
    int32_t *results;
};
_Static_assert(sizeof(void *) == 8 && sizeof(struct vk_swapchain_info) == 104 &&
               offsetof(struct vk_swapchain_info, extent) == 44 &&
               sizeof(struct vk_present_info) == 64 &&
               offsetof(struct vk_present_info, swapchains) == 40, "Vulkan 64-bit ABI");
typedef int (*vk_present)(void *, const struct vk_present_info *);
typedef int (*vk_create_swapchain)(void *, const struct vk_swapchain_info *, const void *, uint64_t *);
typedef void (*vk_destroy_swapchain)(void *, uint64_t, const void *);
typedef void (*vk_get_mem_props)(void *, struct vk_physical_device_memory_properties *);
typedef void (*vk_get_mem_props2)(void *, struct vk_physical_device_memory_properties2 *);
typedef int (*vk_get_pipeline_cache_data)(void *, uint64_t, size_t *, void *);
enum { VK_SUCCESS = 0, VK_SUBOPTIMAL_KHR = 1000001003 };

EXPORT vk_proc vkGetInstanceProcAddr(void *instance, const char *name);
EXPORT vk_proc vkGetDeviceProcAddr(void *device, const char *name);
EXPORT int vkQueuePresentKHR(void *queue, const struct vk_present_info *present_info);
EXPORT int vkCreateSwapchainKHR(void *device, const struct vk_swapchain_info *info,
                               const void *allocator, uint64_t *swapchain);
EXPORT void vkDestroySwapchainKHR(void *device, uint64_t swapchain, const void *allocator);
EXPORT void vkGetPhysicalDeviceMemoryProperties(void *physical_device,
                                                struct vk_physical_device_memory_properties *props);
EXPORT void vkGetPhysicalDeviceMemoryProperties2(void *physical_device,
                                                 struct vk_physical_device_memory_properties2 *props);
EXPORT void vkGetPhysicalDeviceMemoryProperties2KHR(void *physical_device,
                                                    struct vk_physical_device_memory_properties2 *props);
EXPORT int vkGetPipelineCacheData(void *device, uint64_t pipeline_cache,
                                  size_t *data_size, void *data);

static struct {
    vk_get_proc instance, device;
    vk_present present;
    vk_create_swapchain create;
    vk_destroy_swapchain destroy;
    _Atomic(void *) mem_props, mem_props2, mem_props2_khr, pipeline_cache_data;
    void *base;
    void *lib; /* retained while the cached functions can be called */
} vk_loader;
static _Atomic int vk_ready;
static pthread_mutex_t vk_mu = PTHREAD_MUTEX_INITIALIZER;

struct vk_swapchain {
    void *device;
    uint64_t handle;
    uint32_t width, height;
    struct vk_swapchain *next;
};
static struct vk_swapchain *vk_swapchains;
static pthread_mutex_t vk_swapchain_mu = PTHREAD_MUTEX_INITIALIZER;

static void vulkan_remember(void *device, uint64_t handle, uint32_t w, uint32_t h)
{
    if (hb_fd < 0 || !handle || !w || !h)
        return;
    struct vk_swapchain *fresh = malloc(sizeof *fresh);
    pthread_mutex_lock(&vk_swapchain_mu);
    struct vk_swapchain *entry;
    for (entry = vk_swapchains; entry; entry = entry->next)
        if (entry->device == device && entry->handle == handle)
            break;
    if (!entry && fresh) {
        entry = fresh;
        fresh = NULL;
        entry->device = device;
        entry->handle = handle;
        entry->next = vk_swapchains;
        vk_swapchains = entry;
    }
    if (entry) {
        entry->width = w;
        entry->height = h;
    }
    pthread_mutex_unlock(&vk_swapchain_mu);
    free(fresh); /* allocation failure only loses optional size telemetry */
}

static void vulkan_forget(void *device, uint64_t handle)
{
    struct vk_swapchain *removed = NULL;
    pthread_mutex_lock(&vk_swapchain_mu);
    for (struct vk_swapchain **entry = &vk_swapchains; *entry; entry = &(*entry)->next)
        if ((*entry)->device == device && (*entry)->handle == handle) {
            removed = *entry;
            *entry = removed->next;
            break;
        }
    if (!vk_swapchains)
        atomic_store(&vk_drawn, 0);
    pthread_mutex_unlock(&vk_swapchain_mu);
    free(removed);
}

static int vulkan_presented(int result)
{
    return result == VK_SUCCESS || result == VK_SUBOPTIMAL_KHR;
}

static void vulkan_dimensions(const struct vk_present_info *info)
{
    if (hb_fd < 0 || !info || !info->swapchain_count || !info->swapchains ||
        (info->results && !vulkan_presented(info->results[0])))
        return;
    uint32_t w = 0, h = 0;
    int ambiguous = 0;
    pthread_mutex_lock(&vk_swapchain_mu);
    for (struct vk_swapchain *entry = vk_swapchains; entry; entry = entry->next) {
        if (entry->handle != info->swapchains[0])
            continue;
        /* Non-dispatchable handles can coincide across devices. Present
         * supplies no device: report only when all matches agree, rather
         * than guessing or intercepting more queue/device entrypoints. */
        if (w && (w != entry->width || h != entry->height)) {
            ambiguous = 1;
            break;
        }
        w = entry->width;
        h = entry->height;
    }
    if (w && !ambiguous)
        atomic_store(&vk_drawn, 1);
    pthread_mutex_unlock(&vk_swapchain_mu);
    if (!ambiguous)
        report_drawn(w, h, 1);
}

static void *vulkan_optional_export(void *lib, void *base, const char *name, void *self)
{
    void *(*lookup)(void *, const char *) = libc_dlsym_find();
    void *fn = lookup(lib, name);
    if (!fn) {
        dlerror(); /* an optional lookup must not leak its error to dlsym's caller */
        return NULL;
    }
    Dl_info info;
    return fn != self && dladdr(fn, &info) && info.dli_fbase == base ? fn : NULL;
}

static int vulkan_ready(void)
{
    if (atomic_load(&vk_ready))
        return 1;
    /* NOLOAD: a lookup must not load Vulkan into a game that doesn't use
     * it. A failed probe is retryable when the game loads the library.
     * No shim lock is held across dynamic-loader operations. */
    void *lib = dlopen("libvulkan.so.1", RTLD_LAZY | RTLD_NOLOAD);
    if (!lib)
        return 0;
    void *(*lookup)(void *, const char *) = libc_dlsym_find();
    vk_get_proc instance = (vk_get_proc)lookup(lib, "vkGetInstanceProcAddr");
    vk_get_proc device = (vk_get_proc)lookup(lib, "vkGetDeviceProcAddr");
    vk_present present = (vk_present)lookup(lib, "vkQueuePresentKHR");
    Dl_info i, d, p;
    if (!instance || !device || !present || instance == vkGetInstanceProcAddr ||
        device == vkGetDeviceProcAddr || present == vkQueuePresentKHR ||
        !dladdr((void *)instance, &i) || !dladdr((void *)device, &d) || !dladdr((void *)present, &p) ||
        i.dli_fbase != d.dli_fbase || i.dli_fbase != p.dli_fbase) {
        dlclose(lib);
        return 0;
    }
    vk_create_swapchain create = (vk_create_swapchain)vulkan_optional_export(
        lib, i.dli_fbase, "vkCreateSwapchainKHR", (void *)vkCreateSwapchainKHR);
    vk_destroy_swapchain destroy = (vk_destroy_swapchain)vulkan_optional_export(
        lib, i.dli_fbase, "vkDestroySwapchainKHR", (void *)vkDestroySwapchainKHR);
    /* Extent tracking needs both ends of the lifetime. A loader without
     * these exports can still use the original present/resolver hooks. */
    if (!create || !destroy) {
        create = NULL;
        destroy = NULL;
    }
    void *mem_props = vulkan_optional_export(
        lib, i.dli_fbase, "vkGetPhysicalDeviceMemoryProperties",
        (void *)vkGetPhysicalDeviceMemoryProperties);
    void *mem_props2 = vulkan_optional_export(
        lib, i.dli_fbase, "vkGetPhysicalDeviceMemoryProperties2",
        (void *)vkGetPhysicalDeviceMemoryProperties2);
    void *mem_props2_khr = vulkan_optional_export(
        lib, i.dli_fbase, "vkGetPhysicalDeviceMemoryProperties2KHR",
        (void *)vkGetPhysicalDeviceMemoryProperties2KHR);
    void *pipeline_cache_data = vulkan_optional_export(
        lib, i.dli_fbase, "vkGetPipelineCacheData",
        (void *)vkGetPipelineCacheData);
    pthread_mutex_lock(&vk_mu);
    if (!atomic_load(&vk_ready)) {
        vk_loader.instance = instance;
        vk_loader.device = device;
        vk_loader.present = present;
        vk_loader.create = create;
        vk_loader.destroy = destroy;
        atomic_store(&vk_loader.mem_props, mem_props);
        atomic_store(&vk_loader.mem_props2, mem_props2);
        atomic_store(&vk_loader.mem_props2_khr, mem_props2_khr);
        atomic_store(&vk_loader.pipeline_cache_data, pipeline_cache_data);
        vk_loader.base = i.dli_fbase;
        vk_loader.lib = lib;
        lib = NULL;
        atomic_store(&vk_ready, 1); /* the complete immutable table */
    }
    pthread_mutex_unlock(&vk_mu);
    if (lib)
        dlclose(lib); /* another caller initialized the same loader */
    return 1;
}

/* Extension trampolines such as vkGetPhysicalDeviceMemoryProperties2KHR
 * have hidden visibility in Khronos libvulkan.so.1 and are surfaced only
 * through vkGetInstanceProcAddr. Cache a loader-owned trampoline the first
 * time an instance resolves it so our wrapper forwards back to the loader. */
static int vulkan_cache_loader_fn(_Atomic(void *) *slot, vk_proc result, void *self)
{
    if (atomic_load(slot))
        return 1;
    Dl_info info;
    if (!result || (void *)result == self || !dladdr((void *)result, &info) ||
        info.dli_fbase != vk_loader.base)
        return 0;
    void *expected = NULL;
    atomic_compare_exchange_strong(slot, &expected, (void *)result);
    return 1;
}

/* Only replace a result the loader actually supplied. Unsupported
 * commands retain NULL, unrelated commands their exact function pointer,
 * and resolver queries remain hooked when an engine builds its tables. */
static vk_proc vulkan_proc(vk_proc result, const char *name, int instance_level)
{
    if (!result)
        return NULL;
    if (strcmp(name, "vkQueuePresentKHR") == 0)
        return (vk_proc)vkQueuePresentKHR;
    if (strcmp(name, "vkGetInstanceProcAddr") == 0)
        return (vk_proc)vkGetInstanceProcAddr;
    if (strcmp(name, "vkGetDeviceProcAddr") == 0)
        return (vk_proc)vkGetDeviceProcAddr;
    if (vk_loader.create && strcmp(name, "vkCreateSwapchainKHR") == 0)
        return (vk_proc)vkCreateSwapchainKHR;
    if (vk_loader.destroy && strcmp(name, "vkDestroySwapchainKHR") == 0)
        return (vk_proc)vkDestroySwapchainKHR;
    if (hide_shader_cache && strcmp(name, "vkGetPipelineCacheData") == 0)
        return (vk_proc)vkGetPipelineCacheData;
    if (instance_level && vram_budget) {
        if (strcmp(name, "vkGetPhysicalDeviceMemoryProperties") == 0) {
            if (vulkan_cache_loader_fn(&vk_loader.mem_props, result,
                                       (void *)vkGetPhysicalDeviceMemoryProperties))
                return (vk_proc)vkGetPhysicalDeviceMemoryProperties;
        } else if (strcmp(name, "vkGetPhysicalDeviceMemoryProperties2") == 0) {
            if (vulkan_cache_loader_fn(&vk_loader.mem_props2, result,
                                       (void *)vkGetPhysicalDeviceMemoryProperties2))
                return (vk_proc)vkGetPhysicalDeviceMemoryProperties2;
        } else if (strcmp(name, "vkGetPhysicalDeviceMemoryProperties2KHR") == 0) {
            if (vulkan_cache_loader_fn(&vk_loader.mem_props2_khr, result,
                                       (void *)vkGetPhysicalDeviceMemoryProperties2KHR))
                return (vk_proc)vkGetPhysicalDeviceMemoryProperties2KHR;
        }
    }
    return result;
}

EXPORT vk_proc vkGetInstanceProcAddr(void *instance, const char *name)
{
    return vulkan_ready() ? vulkan_proc(vk_loader.instance(instance, name), name, 1) : NULL;
}

EXPORT vk_proc vkGetDeviceProcAddr(void *device, const char *name)
{
    return vulkan_ready() ? vulkan_proc(vk_loader.device(device, name), name, 0) : NULL;
}

EXPORT void vkGetPhysicalDeviceMemoryProperties(void *physical_device,
                                                struct vk_physical_device_memory_properties *props)
{
    vk_get_mem_props fn = vulkan_ready() ? (vk_get_mem_props)atomic_load(&vk_loader.mem_props) : NULL;
    if (!fn) {
        fprintf(stderr, "couchmix-shim: no Vulkan loader to pass vkGetPhysicalDeviceMemoryProperties on to\n");
        abort();
    }
    fn(physical_device, props);
    if (vram_budget && props) {
        int saved_errno = errno;
        vulkan_clamp_memory_properties(props, vram_budget);
        errno = saved_errno;
    }
}

EXPORT void vkGetPhysicalDeviceMemoryProperties2(void *physical_device,
                                                 struct vk_physical_device_memory_properties2 *props)
{
    vk_get_mem_props2 fn = vulkan_ready() ? (vk_get_mem_props2)atomic_load(&vk_loader.mem_props2) : NULL;
    if (!fn) {
        fprintf(stderr, "couchmix-shim: no Vulkan loader to pass vkGetPhysicalDeviceMemoryProperties2 on to\n");
        abort();
    }
    fn(physical_device, props);
    if (vram_budget && props) {
        int saved_errno = errno;
        vulkan_clamp_memory_properties2(props, vram_budget);
        errno = saved_errno;
    }
}

EXPORT void vkGetPhysicalDeviceMemoryProperties2KHR(void *physical_device,
                                                    struct vk_physical_device_memory_properties2 *props)
{
    vk_get_mem_props2 fn = vulkan_ready() ? (vk_get_mem_props2)atomic_load(&vk_loader.mem_props2_khr) : NULL;
    if (!fn && atomic_load(&vk_ready))
        fn = (vk_get_mem_props2)atomic_load(&vk_loader.mem_props2);
    if (!fn) {
        fprintf(stderr, "couchmix-shim: no Vulkan loader to pass vkGetPhysicalDeviceMemoryProperties2KHR on to\n");
        abort();
    }
    fn(physical_device, props);
    if (vram_budget && props) {
        int saved_errno = errno;
        vulkan_clamp_memory_properties2(props, vram_budget);
        errno = saved_errno;
    }
}

EXPORT int vkGetPipelineCacheData(void *device, uint64_t pipeline_cache,
                                  size_t *data_size, void *data)
{
    if (hide_shader_cache) {
        if (data_size)
            *data_size = 0;
        return VK_SUCCESS;
    }
    vk_get_pipeline_cache_data fn =
        vulkan_ready() ? (vk_get_pipeline_cache_data)atomic_load(&vk_loader.pipeline_cache_data) : NULL;
    if (!fn) {
        fprintf(stderr, "couchmix-shim: no Vulkan loader to pass vkGetPipelineCacheData on to\n");
        abort();
    }
    return fn(device, pipeline_cache, data_size, data);
}

EXPORT int vkCreateSwapchainKHR(void *device, const struct vk_swapchain_info *info,
                               const void *allocator, uint64_t *swapchain)
{
    if (!vulkan_ready() || !vk_loader.create) {
        fprintf(stderr, "couchmix-shim: no Vulkan loader to pass vkCreateSwapchainKHR on to\n");
        abort();
    }
    int result = vk_loader.create(device, info, allocator, swapchain);
    int saved_errno = errno;
    if (result == VK_SUCCESS && info && swapchain)
        vulkan_remember(device, *swapchain, info->extent.width, info->extent.height);
    errno = saved_errno;
    return result;
}

EXPORT void vkDestroySwapchainKHR(void *device, uint64_t swapchain, const void *allocator)
{
    if (!vulkan_ready() || !vk_loader.destroy) {
        fprintf(stderr, "couchmix-shim: no Vulkan loader to pass vkDestroySwapchainKHR on to\n");
        abort();
    }
    int saved_errno = errno;
    vulkan_forget(device, swapchain);
    errno = saved_errno;
    vk_loader.destroy(device, swapchain, allocator);
}

EXPORT int vkQueuePresentKHR(void *queue, const struct vk_present_info *present_info)
{
    if (!vulkan_ready()) {
        fprintf(stderr, "couchmix-shim: no Vulkan loader to pass vkQueuePresentKHR on to\n");
        abort();
    }
    depth++;
    int result = vk_loader.present(queue, present_info);
    int saved_errno = errno;
    /* SUCCESS and SUBOPTIMAL both queued a presentation. An out-of-date
     * swapchain or lost device is not a frame and cannot finish launch.
     * The driver's aggregate result and per-swapchain results are intact. */
    if (vulkan_presented(result))
        vulkan_dimensions(present_info);
    if (--depth == 0 && vulkan_presented(result))
        presented();
    errno = saved_errno;
    return result;
}

static void *vulkan_dlsym(void *result, const char *name)
{
    int instance = strcmp(name, "vkGetInstanceProcAddr") == 0;
    int device = strcmp(name, "vkGetDeviceProcAddr") == 0;
    int present = strcmp(name, "vkQueuePresentKHR") == 0;
    int create = strcmp(name, "vkCreateSwapchainKHR") == 0;
    int destroy = strcmp(name, "vkDestroySwapchainKHR") == 0;
    int mem = vram_budget && strcmp(name, "vkGetPhysicalDeviceMemoryProperties") == 0;
    int mem2 = vram_budget && strcmp(name, "vkGetPhysicalDeviceMemoryProperties2") == 0;
    int mem2_khr = vram_budget && strcmp(name, "vkGetPhysicalDeviceMemoryProperties2KHR") == 0;
    int pcache = hide_shader_cache && strcmp(name, "vkGetPipelineCacheData") == 0;
    if (!instance && !device && !present && !create && !destroy && !mem && !mem2 && !mem2_khr && !pcache)
        return result;
    if (!atomic_load(&vk_ready)) {
        /* Do not even probe the loader for a layer's successful lookup:
         * a failed NOLOAD probe would leave a spurious dlerror. Normal
         * system loaders are libvulkan.so[.1] or its versioned target. */
        Dl_info info;
        if (!dladdr(result, &info) || !info.dli_fname)
            return result;
        const char *base = strrchr(info.dli_fname, '/');
        base = base ? base + 1 : info.dli_fname;
        if (strcmp(base, "libvulkan.so") != 0 && strcmp(base, "libvulkan.so.1") != 0 &&
            strncmp(base, "libvulkan.so.1.", 15) != 0)
            return result;
    }
    if (!vulkan_ready())
        return result;
    void *original = (void *)vk_loader.present;
    if (instance)
        original = (void *)vk_loader.instance;
    else if (device)
        original = (void *)vk_loader.device;
    else if (create)
        original = (void *)vk_loader.create;
    else if (destroy)
        original = (void *)vk_loader.destroy;
    else if (mem)
        original = atomic_load(&vk_loader.mem_props);
    else if (mem2)
        original = atomic_load(&vk_loader.mem_props2);
    else if (mem2_khr)
        original = atomic_load(&vk_loader.mem_props2_khr);
    else if (pcache)
        original = atomic_load(&vk_loader.pipeline_cache_data);
    return result == original ? (void *)vulkan_proc((vk_proc)result, name, 1) : result;
}

/* ── the window's app id, and no cursor ─────────────────────────────────── */

/* With COUCHMIX_APP_ID, every xdg_toplevel the game makes has that app id,
 * whatever the game asks for: labwc's window rules (Lower as it maps, no
 * decorations), the supervisor's focus and close, and the bench find the
 * game's window by it. SDL sets it from SDL_VIDEO_WAYLAND_WMCLASS; GLFW
 * (Defold's window, many a port's) sets none unless the game asks, and its
 * window had the empty app id.
 *
 * Every request a client sends reaches libwayland-client's
 * wl_proxy_marshal_array_flags: the protocol's inline functions call
 * wl_proxy_marshal_flags, and it and the older wl_proxy_marshal* call that
 * through their library's PLT (Debian's build: readelf -r has the slot), so
 * the shim stands in for it there too, as it does for a client's own call,
 * whether the game links libwayland-client or dlopen()s it as GLFW does.
 * After xdg_surface.get_toplevel it sends set_app_id on the new toplevel,
 * before the game can commit its first frame; a set_app_id of the game's
 * own goes with the console's string.
 *
 * With COUCHMIX_HIDE_CURSOR=1 the pointer is hidden over the game's
 * windows, as the old runner hid it (SDL_ShowCursor). The jail passes the
 * console's XCURSOR_SIZE on to no one, and it wouldn't do: a client draws
 * its own cursor (GLFW, from libwayland-cursor's built-in arrow when it
 * finds no theme), or asks the compositor for a shape (SDL 2.32 and 3,
 * through cursor-shape-v1), which labwc draws from its own. So the shim
 * sends each wl_pointer.set_cursor with no surface, and each
 * wp_cursor_shape_device_v1.set_shape as set_cursor with none on that
 * device's pointer, with the client's serial: a cursor of none hides the
 * pointer while it's over the client's surfaces. A device's pointer is the
 * one it was made for (get_pointer); it's forgotten when either goes. */

/* wayland-util.h's, as much as the shim needs. */
struct wl_message {
    const char *name, *signature;
    const void **types;
};
struct wl_interface {
    const char *name;
    int version, method_count;
    const struct wl_message *methods;
    int event_count;
    const struct wl_message *events;
};
union wl_argument {
    int32_t i;
    uint32_t u;
    const char *s;
    void *o;
};

#define WL_LIB "libwayland-client.so.0"
#define WL_MARSHAL_FLAG_DESTROY 1
static void wrap_forget(void *proxy); /* the scale's, below */
typedef void *(*marshal_fn)(void *, uint32_t, const struct wl_interface *, uint32_t, uint32_t, union wl_argument *);
static marshal_fn marshal_next;
static const char *(*proxy_class)(void *);
static uint32_t (*proxy_version)(void *);
static pthread_once_t wl_once = PTHREAD_ONCE_INIT;
static _Atomic int set_app_id_op = -1; /* xdg_toplevel's, once the game has made one */
static void (*proxy_destroy_next)(void *);

/* wp_cursor_shape_device_v1 proxy -> the wl_pointer it was made for. */
#define SHAPE_DEVICES 16
static struct {
    void *device, *pointer;
} shapes[SHAPE_DEVICES];
static _Atomic int shape_count;
static pthread_mutex_t shape_mu = PTHREAD_MUTEX_INITIALIZER;

#define WL_POINTER_SET_CURSOR 0
#define WL_POINTER_RELEASE 1
#define SHAPE_DEVICE_DESTROY 0
#define SHAPE_DEVICE_SET_SHAPE 1

static void shape_remember(void *device, void *pointer)
{
    pthread_mutex_lock(&shape_mu);
    for (int i = 0; i < SHAPE_DEVICES; i++)
        if (!shapes[i].device) {
            shapes[i].device = device, shapes[i].pointer = pointer;
            atomic_fetch_add(&shape_count, 1);
            break;
        }
    pthread_mutex_unlock(&shape_mu);
}

static void *shape_pointer(void *device)
{
    void *p = NULL;
    pthread_mutex_lock(&shape_mu);
    for (int i = 0; i < SHAPE_DEVICES; i++)
        if (shapes[i].device == device)
            p = shapes[i].pointer;
    pthread_mutex_unlock(&shape_mu);
    return p;
}

/* A proxy that goes: a device, or a pointer, whose devices are forgotten. */
static void shape_forget(void *proxy)
{
    if (!atomic_load(&shape_count))
        return;
    pthread_mutex_lock(&shape_mu);
    for (int i = 0; i < SHAPE_DEVICES; i++)
        if (shapes[i].device && (shapes[i].device == proxy || shapes[i].pointer == proxy)) {
            shapes[i].device = shapes[i].pointer = NULL;
            atomic_fetch_sub(&shape_count, 1);
        }
    pthread_mutex_unlock(&shape_mu);
}

/* proxy_class and proxy_version from marshal_next's library, as oal_init
 * does: without them, no app id, but the requests go. */
static void wl_init(void)
{
    marshal_fn m = __atomic_load_n(&marshal_next, __ATOMIC_ACQUIRE);
    if (!m) {
        m = real_in(WL_LIB, "wl_proxy_marshal_array_flags");
        __atomic_store_n(&marshal_next, m, __ATOMIC_RELEASE);
    }
    proxy_class = beside((void *)m, "wl_proxy_get_class");
    proxy_version = beside((void *)m, "wl_proxy_get_version");
}

/* The cursor requests, hidden: -> 1 if this request was one, its
 * replacement sent (or nothing, for a shape no pointer of ours is for). */
static int cursor_request(void *proxy, uint32_t opcode, const struct wl_interface *iface, uint32_t version,
                          uint32_t flags, union wl_argument *args, void **made)
{
    *made = NULL;
    if (opcode > 1)
        return 0;
    marshal_fn m = __atomic_load_n(&marshal_next, __ATOMIC_ACQUIRE);
    const char *cls = proxy_class(proxy);
    if (strcmp(cls, "wl_pointer") == 0) {
        if (opcode == WL_POINTER_SET_CURSOR) { /* (serial, surface, hotspot x, y) */
            union wl_argument none[4] = {{.u = args[0].u}, {.o = NULL}, {.i = 0}, {.i = 0}};
            m(proxy, opcode, iface, version, flags, none);
            return 1;
        }
        shape_forget(proxy); /* release: its devices are no use now */
        return 0;
    }
    if (strcmp(cls, "wp_cursor_shape_device_v1") != 0)
        return 0;
    if (opcode == SHAPE_DEVICE_DESTROY) {
        shape_forget(proxy);
        return 0;
    }
    void *pointer = shape_pointer(proxy); /* set_shape(serial, shape) */
    if (pointer) {
        union wl_argument none[4] = {{.u = args[0].u}, {.o = NULL}, {.i = 0}, {.i = 0}};
        m(pointer, WL_POINTER_SET_CURSOR, NULL, proxy_version(pointer), 0, none);
    }
    return 1;
}

/* Wayland sizes are a fallback for games without tracked Vulkan presents.
 * Its buffer requests alone cannot distinguish a large cursor buffer
 * from a window, so a known Vulkan swapchain takes precedence. */
static void buffer_request(void *proxy, uint32_t opcode, union wl_argument *args)
{
    if (atomic_load(&vk_drawn))
        return;
    int32_t w, h;
    if (opcode == 0 && strcmp(proxy_class(proxy), "wl_shm_pool") == 0) {
        w = args[2].i, h = args[3].i; /* create_buffer(id, offset, width, height, stride, format) */
    } else if ((opcode == 2 || opcode == 3) && strcmp(proxy_class(proxy), "zwp_linux_buffer_params_v1") == 0) {
        int k = opcode == 3; /* create(width, height, ...), create_immed(id, width, height, ...) */
        w = args[k].i, h = args[k + 1].i;
    } else {
        return;
    }
    if (w < 64 || h < 64)
        return;
    report_drawn((uint32_t)w, (uint32_t)h, 0);
}

EXPORT void *wl_proxy_marshal_array_flags(void *proxy, uint32_t opcode, const struct wl_interface *iface,
                                          uint32_t version, uint32_t flags, union wl_argument *args)
{
    pthread_once(&wl_once, wl_init);
    marshal_fn m = __atomic_load_n(&marshal_next, __ATOMIC_ACQUIRE);
    if (hb_fd >= 0 && proxy_class && opcode <= 3)
        buffer_request(proxy, opcode, args);
    if (flags & WL_MARSHAL_FLAG_DESTROY)
        wrap_forget(proxy); /* a destructor request (release, destroy): libwayland-client frees it within */
    if ((!app_id && !hide_cursor) || !proxy_class || !proxy_version)
        return m(proxy, opcode, iface, version, flags, args);
    void *made;
    if (hide_cursor && cursor_request(proxy, opcode, iface, version, flags, args, &made))
        return made;
    union wl_argument ours = {.s = app_id};
    int op = atomic_load(&set_app_id_op);
    if (app_id && op >= 0 && (int)opcode == op && strcmp(proxy_class(proxy), "xdg_toplevel") == 0)
        return m(proxy, opcode, iface, version, flags, &ours);
    made = m(proxy, opcode, iface, version, flags, args);
    if (made && hide_cursor && iface && iface->name && strcmp(iface->name, "wp_cursor_shape_device_v1") == 0 &&
        strcmp(proxy_class(proxy), "wp_cursor_shape_manager_v1") == 0)
        shape_remember(made, args[1].o); /* get_pointer(new id, wl_pointer) */
    if (app_id && made && iface && iface->name && strcmp(iface->name, "xdg_toplevel") == 0) {
        for (int i = 0; i < iface->method_count; i++) {
            if (strcmp(iface->methods[i].name, "set_app_id") != 0)
                continue;
            atomic_store(&set_app_id_op, i);
            m(made, (uint32_t)i, NULL, proxy_version(made), 0, &ours);
            break;
        }
    }
    return made;
}

/* ── the screen's density, hidden ──────────────────────────────────────── */

/* With COUCHMIX_HIDE_SCALE=1 every output the game sees is at scale 1, at
 * its logical size. A 4K TV is run at scale 2 (couchmix-system), so its
 * logical size is 1920x1080: the compositor configures a fullscreen
 * window at 1920x1080 and scales a buffer of that size up to the screen,
 * and a game that knew no better would draw at that. What tells a game
 * the screen is denser is hidden: wl_output.scale (2, sent as 1),
 * wl_output.mode (3840x2160, sent as 1920x1080: what a game asking for
 * fullscreen at the desktop's mode asks for, and what SDL2 divides by
 * xdg-output's logical size for a window's scale),
 * wl_surface.preferred_buffer_scale (as 1) and
 * wp_fractional_scale_v1.preferred_scale (as 120, which is 1). Shown
 * them, GLFW 3.4 (Defold's engine, whatever its high_dpi) drew at
 * 3840x2160, and so did SDL2 and SDL3 windows that asked for high
 * density.
 *
 * libwayland-client calls a proxy's listener, the table of functions a
 * client gives wl_proxy_add_listener, through libffi, where nothing can
 * stand in. So for those three interfaces the shim gives it a table of
 * its own, the game's functions with the shim's in the slots above, which
 * pass each event on to the game's with its numbers changed; and
 * wl_proxy_get_listener gives the game's own table back. A client that
 * takes events as arrays instead, through wl_proxy_add_dispatcher
 * (wayland-rs's system backend: winit's, so Bevy's), has the shim's
 * dispatcher put in front of its own, which changes the same events and
 * passes every event on; wl_proxy_get_listener gives it its own data
 * back. A wl_output's modes are held until its done, by which time its
 * scale has come (wlroots sends the mode first), and sent again, divided
 * anew, at a done that changed only the scale. A scale that isn't a whole
 * number is sent by wl_output as the next one up, so the console uses
 * whole ones.
 *
 * Told the truth: a proxy at a version whose events the shim doesn't know
 * (wl_output above 4, wl_surface above 6, wp_fractional_scale_v1 above
 * 1), since its listener would have slots the shim's table hasn't; and a
 * game that speaks Wayland without libwayland-client (wayland-rs's
 * pure-Rust backend).
 *
 * A wrap outlives its proxy, as a spare for the next proxy of its kind:
 * another thread may be dispatching one of the proxy's events as the game
 * destroys it, with libwayland-client reading the wrap's table. The
 * shim's functions find a proxy's wrap, and take what they need of it,
 * under wrap_mu, which is never held over a call to libwayland-client or
 * the game. */

#define WRAP_EVENTS 6 /* wl_output's at version 4: geometry, mode, done, scale, name, description */
#define HELD_MODES 16

enum { WRAP_OUTPUT = 1, WRAP_SURFACE, WRAP_FRACTIONAL };
#define OUTPUT_MODE 1
#define OUTPUT_DONE 2
#define OUTPUT_SCALE 3
#define SURFACE_BUFFER_SCALE 2
#define FRACTIONAL_SCALE 0

typedef int (*dispatcher_fn)(const void *, void *, uint32_t, const struct wl_message *, union wl_argument *);

struct wrap {
    void (*table[WRAP_EVENTS])(void); /* a listener's: what libwayland-client calls */
    void (**theirs)(void);            /* the game's listener; or */
    dispatcher_fn dispatcher;         /* the game's dispatcher, */
    const void *dispatcher_data;      /* and what it's given as the implementation */
    void *proxy;                      /* NULL: a spare */
    int kind;
    struct wrap *next;
    int scale;      /* a wl_output's, as the compositor last sent it */
    int sent_scale; /* what its modes were last divided by */
    int nmodes;     /* its modes, as the compositor last sent them */
    int fresh;      /* modes came since the last done */
    const struct wl_message *mode_msg;      /* wl_output.mode's, for a dispatcher */
    union wl_argument modes[HELD_MODES][4]; /* flags, width, height, refresh */
};

static struct wrap *wraps; /* every one, a proxy's or a spare */
static _Atomic int live_wraps;
static pthread_mutex_t wrap_mu = PTHREAD_MUTEX_INITIALIZER;
static int (*add_listener_next)(void *, void (**)(void), void *);
static int (*add_dispatcher_next)(void *, dispatcher_fn, const void *, void *);
static const void *(*get_listener_next)(void *);

/* name in libwayland-client: the one the game's requests go to, if they
 * have gone, or the soname's. */
static void *wl_next(const char *name)
{
    marshal_fn m = __atomic_load_n(&marshal_next, __ATOMIC_ACQUIRE);
    void *p = m ? beside((void *)m, name) : NULL;
    return p ? p : real_in(WL_LIB, name);
}

/* The proxy's wrap, under wrap_mu. */
static struct wrap *wrap_find(void *proxy)
{
    if (!proxy)
        return NULL;
    struct wrap *w = wraps;
    while (w && w->proxy != proxy)
        w = w->next;
    return w;
}

/* A proxy gone (a destructor request, or wl_proxy_destroy): its wrap a
 * spare. */
static void wrap_forget(void *proxy)
{
    if (!atomic_load(&live_wraps) || !proxy)
        return;
    pthread_mutex_lock(&wrap_mu);
    for (struct wrap *w = wraps; w; w = w->next)
        if (w->proxy == proxy) {
            w->proxy = NULL;
            atomic_fetch_sub(&live_wraps, 1);
        }
    pthread_mutex_unlock(&wrap_mu);
}

typedef void (*mode_fn)(void *, void *, uint32_t, int32_t, int32_t, int32_t);
typedef void (*done_fn)(void *, void *);
typedef void (*int_fn)(void *, void *, int32_t);
typedef void (*uint_fn)(void *, void *, uint32_t);

/* Where a proxy's events go, as scaled_event takes it from the wrap. */
struct to_game {
    int kind;
    void (**theirs)(void);
    dispatcher_fn dispatcher;
    const void *dispatcher_data;
};

static void deliver(const struct to_game *g, void *data, void *proxy, uint32_t opcode, const struct wl_message *msg,
                    union wl_argument *a)
{
    if (g->dispatcher) {
        g->dispatcher(g->dispatcher_data, proxy, opcode, msg, a);
        return;
    }
    void (*fn)(void) = g->theirs[opcode];
    if (!fn)
        return;
    if (g->kind == WRAP_OUTPUT && opcode == OUTPUT_MODE)
        ((mode_fn)fn)(data, proxy, a[0].u, a[1].i, a[2].i, a[3].i);
    else if (g->kind == WRAP_OUTPUT && opcode == OUTPUT_DONE)
        ((done_fn)fn)(data, proxy);
    else if (g->kind == WRAP_FRACTIONAL)
        ((uint_fn)fn)(data, proxy, a[0].u);
    else /* wl_output.scale, wl_surface.preferred_buffer_scale */
        ((int_fn)fn)(data, proxy, a[0].i);
}

/* One of a wrapped proxy's events, from the shim's table (its arguments
 * gathered into a) or its dispatcher (every event): changed, held, or
 * passed on as it came. An event of a proxy gone goes nowhere. */
static void scaled_event(void *data, void *proxy, uint32_t opcode, const struct wl_message *msg, union wl_argument *a)
{
    struct to_game g = {0};
    union wl_argument held[HELD_MODES][4];
    const struct wl_message *mode_msg = NULL;
    int found = 0, pass = 1, nheld = 0;
    pthread_mutex_lock(&wrap_mu);
    struct wrap *w = wrap_find(proxy);
    if (w) {
        found = 1;
        g = (struct to_game){w->kind, w->theirs, w->dispatcher, w->dispatcher_data};
        if (w->kind == WRAP_OUTPUT && opcode == OUTPUT_MODE) {
            if (!w->fresh)
                w->nmodes = 0, w->fresh = 1;
            if (w->nmodes < HELD_MODES)
                memcpy(w->modes[w->nmodes++], a, sizeof w->modes[0]);
            if (msg)
                w->mode_msg = msg;
            pass = 0;
        } else if (w->kind == WRAP_OUTPUT && opcode == OUTPUT_SCALE) {
            w->scale = a[0].i;
            a[0].i = 1;
        } else if (w->kind == WRAP_OUTPUT && opcode == OUTPUT_DONE) {
            int s = w->scale > 1 ? w->scale : 1;
            if (w->fresh || (w->nmodes && s != w->sent_scale)) {
                for (; nheld < w->nmodes; nheld++) {
                    memcpy(held[nheld], w->modes[nheld], sizeof held[0]);
                    held[nheld][1].i /= s, held[nheld][2].i /= s;
                }
                w->sent_scale = s;
            }
            w->fresh = 0;
            mode_msg = w->mode_msg;
        } else if (w->kind == WRAP_SURFACE && opcode == SURFACE_BUFFER_SCALE) {
            a[0].i = 1;
        } else if (w->kind == WRAP_FRACTIONAL && opcode == FRACTIONAL_SCALE) {
            a[0].u = 120;
        }
    }
    pthread_mutex_unlock(&wrap_mu);
    if (!found || !pass)
        return;
    for (int i = 0; i < nheld; i++)
        deliver(&g, data, proxy, OUTPUT_MODE, mode_msg, held[i]);
    deliver(&g, data, proxy, opcode, msg, a);
}

static void output_mode(void *data, void *output, uint32_t flags, int32_t width, int32_t height, int32_t refresh)
{
    union wl_argument a[4] = {{.u = flags}, {.i = width}, {.i = height}, {.i = refresh}};
    scaled_event(data, output, OUTPUT_MODE, NULL, a);
}

static void output_done(void *data, void *output) { scaled_event(data, output, OUTPUT_DONE, NULL, NULL); }

static void output_scale(void *data, void *output, int32_t factor)
{
    union wl_argument a[1] = {{.i = factor}};
    scaled_event(data, output, OUTPUT_SCALE, NULL, a);
}

static void surface_scale(void *data, void *surface, int32_t factor)
{
    union wl_argument a[1] = {{.i = factor}};
    scaled_event(data, surface, SURFACE_BUFFER_SCALE, NULL, a);
}

static void fractional_scale(void *data, void *fractional, uint32_t scale)
{
    union wl_argument a[1] = {{.u = scale}};
    scaled_event(data, fractional, FRACTIONAL_SCALE, NULL, a);
}

static int scale_dispatcher(const void *impl, void *proxy, uint32_t opcode, const struct wl_message *msg,
                            union wl_argument *args)
{
    scaled_event(NULL, proxy, opcode, msg, args);
    return 0;
}

/* The kind of wrap the proxy needs, and how many events its listener
 * has at its version; 0 for none. */
static int wrap_kind(void *proxy, int *events)
{
    const char *cls = proxy_class(proxy);
    uint32_t v = proxy_version(proxy);
    if (!cls)
        return 0;
    if (strcmp(cls, "wl_output") == 0 && v >= 2 && v <= 4) {
        *events = v == 4 ? 6 : 4;
        return WRAP_OUTPUT;
    }
    if (strcmp(cls, "wl_surface") == 0 && v == 6) {
        *events = 4; /* enter, leave, preferred_buffer_scale, preferred_buffer_transform */
        return WRAP_SURFACE;
    }
    if (strcmp(cls, "wp_fractional_scale_v1") == 0 && v == 1) {
        *events = 1;
        return WRAP_FRACTIONAL;
    }
    return 0;
}

/* A wrap for the proxy if the shim changes its events, the game's
 * listener (theirs) or dispatcher in it: a spare of its kind, or a new
 * one. NULL to pass the add straight on: a proxy with a listener or a
 * dispatcher already, which libwayland-client refuses (the game's error;
 * the first stays). First in the list, so that it's found before a wrap
 * a proxy gone unseen at the same address left; and there before
 * libwayland-client has the table or the dispatcher, since another
 * thread may dispatch the proxy's events as soon as it has. */
static struct wrap *wrap_start(void *proxy, void (**theirs)(void), dispatcher_fn dispatcher, const void *data)
{
    if (!hide_scale)
        return NULL;
    pthread_once(&wl_once, wl_init);
    int kind, n = 0;
    if (!proxy_class || !proxy_version || !(kind = wrap_kind(proxy, &n)))
        return NULL;
    const void *(*gl_next)(void *) = __atomic_load_n(&get_listener_next, __ATOMIC_ACQUIRE);
    if (!gl_next) {
        gl_next = (const void *(*)(void *))wl_next("wl_proxy_get_listener");
        __atomic_store_n(&get_listener_next, gl_next, __ATOMIC_RELEASE);
    }
    if (gl_next(proxy))
        return NULL;
    pthread_mutex_lock(&wrap_mu);
    struct wrap **p = &wraps;
    while (*p && ((*p)->proxy || (*p)->kind != kind))
        p = &(*p)->next;
    struct wrap *w = *p;
    if (w) {
        *p = w->next;
    } else if (!(w = calloc(1, sizeof *w))) {
        pthread_mutex_unlock(&wrap_mu);
        return NULL;
    }
    w->kind = kind;
    w->theirs = theirs, w->dispatcher = dispatcher, w->dispatcher_data = data;
    w->scale = w->sent_scale = w->nmodes = w->fresh = 0;
    w->mode_msg = NULL;
    if (theirs) {
        for (int i = 0; i < n; i++)
            w->table[i] = theirs[i];
        if (kind == WRAP_FRACTIONAL) {
            w->table[FRACTIONAL_SCALE] = (void (*)(void))fractional_scale;
        } else if (kind == WRAP_SURFACE) {
            w->table[SURFACE_BUFFER_SCALE] = (void (*)(void))surface_scale;
        } else {
            w->table[OUTPUT_MODE] = (void (*)(void))output_mode;
            w->table[OUTPUT_DONE] = (void (*)(void))output_done;
            w->table[OUTPUT_SCALE] = (void (*)(void))output_scale;
        }
    }
    w->proxy = proxy;
    w->next = wraps;
    wraps = w;
    atomic_fetch_add(&live_wraps, 1);
    pthread_mutex_unlock(&wrap_mu);
    return w;
}

/* libwayland-client's answer to the add: taken, any other wrap at the
 * proxy's address is a spare; refused, this one is. */
static void wrap_end(struct wrap *w, int r)
{
    pthread_mutex_lock(&wrap_mu);
    void *proxy = w->proxy;
    for (struct wrap *o = wraps; o; o = o->next)
        if (o->proxy && o->proxy == proxy && (r == 0) != (o == w)) {
            o->proxy = NULL;
            atomic_fetch_sub(&live_wraps, 1);
        }
    pthread_mutex_unlock(&wrap_mu);
}

EXPORT int wl_proxy_add_listener(void *proxy, void (**impl)(void), void *data)
{
    int (*next)(void *, void (**)(void), void *) = __atomic_load_n(&add_listener_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (int (*)(void *, void (**)(void), void *))wl_next("wl_proxy_add_listener");
        __atomic_store_n(&add_listener_next, next, __ATOMIC_RELEASE);
    }
    struct wrap *w = impl ? wrap_start(proxy, impl, NULL, NULL) : NULL;
    if (!w)
        return next(proxy, impl, data);
    int r = next(proxy, w->table, data);
    wrap_end(w, r);
    return r;
}

EXPORT int wl_proxy_add_dispatcher(void *proxy, dispatcher_fn dispatcher, const void *impl, void *data)
{
    int (*next)(void *, dispatcher_fn, const void *, void *) =
        __atomic_load_n(&add_dispatcher_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (int (*)(void *, dispatcher_fn, const void *, void *))wl_next("wl_proxy_add_dispatcher");
        __atomic_store_n(&add_dispatcher_next, next, __ATOMIC_RELEASE);
    }
    struct wrap *w = dispatcher ? wrap_start(proxy, NULL, dispatcher, impl) : NULL;
    if (!w)
        return next(proxy, dispatcher, impl, data);
    int r = next(proxy, scale_dispatcher, w->table, data);
    wrap_end(w, r);
    return r;
}

EXPORT const void *wl_proxy_get_listener(void *proxy)
{
    const void *(*next)(void *) = __atomic_load_n(&get_listener_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (const void *(*)(void *))wl_next("wl_proxy_get_listener");
        __atomic_store_n(&get_listener_next, next, __ATOMIC_RELEASE);
    }
    const void *l = next(proxy);
    if (!l || !atomic_load(&live_wraps))
        return l;
    pthread_mutex_lock(&wrap_mu);
    struct wrap *w = wrap_find(proxy);
    if (w && l == (const void *)w->table)
        l = w->theirs ? (const void *)w->theirs : w->dispatcher_data;
    pthread_mutex_unlock(&wrap_mu);
    return l;
}

/* A proxy destroyed with no request (wl_pointer_destroy, for a pointer
 * from before release): forgotten if it's a pointer of a shape device's.
 * Everything else straight through. */
EXPORT void wl_proxy_destroy(void *proxy)
{
    void (*next)(void *) = __atomic_load_n(&proxy_destroy_next, __ATOMIC_ACQUIRE);
    if (!next) {
        marshal_fn m = __atomic_load_n(&marshal_next, __ATOMIC_ACQUIRE);
        next = (void (*)(void *))(m ? beside((void *)m, "wl_proxy_destroy") : NULL);
        if (!next)
            next = (void (*)(void *))real_in(WL_LIB, "wl_proxy_destroy");
        __atomic_store_n(&proxy_destroy_next, next, __ATOMIC_RELEASE);
    }
    shape_forget(proxy);
    wrap_forget(proxy);
    next(proxy);
}

/* ── fullscreen ────────────────────────────────────────────────────────── */

EXPORT void *SDL_CreateWindow(uint64_t r0, uint64_t r1, uint64_t r2, uint64_t r3, uint64_t r4, uint64_t r5)
{
    static int major;
    raw6 next = __atomic_load_n(&SDL_CreateWindow_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (raw6)real("SDL_CreateWindow");
        __atomic_store_n(&SDL_CreateWindow_next, next, __ATOMIC_RELEASE);
    }
    int m = __atomic_load_n(&major, __ATOMIC_ACQUIRE);
    if (!m) {
        m = sdl_major((void *)next);
        __atomic_store_n(&major, m ? m : -1, __ATOMIC_RELEASE);
    }
    /* (title, x, y, w, h, Uint32 flags). A game's own fullscreen (its
     * mode, which SDL scales to the screen) stays: made desktop
     * fullscreen, a game that sets its viewport once draws in a corner. */
    if (fullscreen && m == 2 && !((uint32_t)r5 & SDL_WINDOW_FULLSCREEN))
        r5 = (uint32_t)r5 | SDL_WINDOW_FULLSCREEN_DESKTOP;
    else if (fullscreen && m == 3) /* (title, w, h, SDL_WindowFlags flags) */
        r3 |= 0x1;                 /* SDL_WINDOW_FULLSCREEN */
    return next(r0, r1, r2, r3, r4, r5);
}

/* ── the event pump ────────────────────────────────────────────────────── */

/* A game on a still screen (a menu waiting for a key) may present nothing
 * for seconds while it pumps SDL's events: alive, an H line half a second
 * after the last line. A pause wanted while it isn't presenting takes
 * effect here (the present would, if one came within 0.1 s). SDL2's int
 * and SDL3's bool both come back in the return register; a bool only in
 * its low byte. */
static void pumped(void)
{
    if (atomic_load(&hb_fd) < 0 || !atomic_load(&started))
        return;
    uint64_t last = __atomic_load_n(&last_line_us, __ATOMIC_ACQUIRE), t = now_us();
    pthread_mutex_lock(&mu);
    int p = pause_wanted && !quitting;
    int lp = live_paused && !quitting;
    pthread_mutex_unlock(&mu);
    if (live_stream) {
        if (!lp && t > last && t - last >= 500000)
            beat('H', atomic_load(&frame), t);
        return;
    }
    if (p && t > last && t - last >= 100000)
        pause_here();
    else if (t > last && t - last >= 500000)
        beat('H', atomic_load(&frame), t);
}

/* Godot's low-CPU main loop sleeps for a few milliseconds even when no
 * frame changes. Its statically bundled SDL and background Wayland
 * thread cannot provide our SDL pump checkpoint. A short sleep made by
 * the main or presenting thread in the executable is an idle checkpoint
 * instead. Long script sleeps, another thread's sleeps, and driver/library
 * waits do not prove the game is healthy. The original return and interrupted
 * remainder are preserved; a failed sleep isn't a checkpoint. */
static int (*nanosleep_next)(const struct timespec *, struct timespec *);

EXPORT int nanosleep(const struct timespec *requested, struct timespec *remaining)
{
    int (*next)(const struct timespec *, struct timespec *) =
        __atomic_load_n(&nanosleep_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = real("nanosleep");
        __atomic_store_n(&nanosleep_next, next, __ATOMIC_RELEASE);
    }
    int checkpoint = requested && requested->tv_sec == 0 && requested->tv_nsec >= 0 &&
                     requested->tv_nsec <= 100000000L &&
                     main_loop_caller(__builtin_return_address(0));
    int rc = next(requested, remaining);
    int saved_errno = errno;
    if (rc == 0 && checkpoint)
        pumped();
    errno = saved_errno;
    return rc;
}

/* Godot's Wayland low-CPU loop can wait for compositor frames instead of
 * sleeping. Its nonblocking event poll still runs on the main thread.
 * A successful poll with timeout zero on the main or presenting thread in
 * the executable is a cooperative checkpoint; do not touch blocking polls,
 * driver waits or background threads. As with SDL_PollEvent, an empty poll
 * counts, but a loop that polls without doing useful work cannot be
 * distinguished from healthy idle. */
typedef int (*poll_fn)(struct pollfd *, nfds_t, int);
static poll_fn poll_next;

EXPORT int poll(struct pollfd *fds, nfds_t count, int timeout)
{
    poll_fn next = __atomic_load_n(&poll_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (poll_fn)real("poll");
        __atomic_store_n(&poll_next, next, __ATOMIC_RELEASE);
    }
    int checkpoint = timeout == 0 && main_loop_caller(__builtin_return_address(0));
    int rc = next(fds, count, timeout);
    int saved_errno = errno;
    if (rc >= 0 && checkpoint)
        pumped();
    errno = saved_errno;
    return rc;
}

EXPORT uint64_t SDL_PollEvent(uint64_t ev)
{
    raw1 next = __atomic_load_n(&SDL_PollEvent_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (raw1)real("SDL_PollEvent");
        __atomic_store_n(&SDL_PollEvent_next, next, __ATOMIC_RELEASE);
    }
    pumped();
    return next(ev);
}

EXPORT void SDL_PumpEvents(void)
{
    void (*next)(void) = __atomic_load_n(&SDL_PumpEvents_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (void (*)(void))real("SDL_PumpEvents");
        __atomic_store_n(&SDL_PumpEvents_next, next, __ATOMIC_RELEASE);
    }
    pumped();
    next();
}

#define WAIT_SLICE_MS 250

typedef const char *(*sdl_get_error_fn)(void);
static sdl_get_error_fn sdl_get_error_next;
static int sdl_get_error_checked;

/* SDL_WaitEventTimeout(event, ms), ms -1 for ever (SDL2 and SDL3): waited
 * a quarter second at a time, so a game waiting on a key stays alive and
 * can be paused. */
static uint64_t wait_sliced(uint64_t ev, int32_t ms)
{
    raw2 next = __atomic_load_n(&SDL_WaitEventTimeout_next, __ATOMIC_ACQUIRE);
    if (!next) {
        void *p = sdl_find("SDL_WaitEventTimeout");
        if (p) {
            next = (raw2)p;
            __atomic_store_n(&SDL_WaitEventTimeout_next, next, __ATOMIC_RELEASE);
        } else if (ms < 0) {
            raw1 wait_fn = __atomic_load_n(&SDL_WaitEvent_next, __ATOMIC_ACQUIRE);
            if (wait_fn) {
                pumped();
                return wait_fn(ev);
            }
        }
        if (!next) {
            next = (raw2)real("SDL_WaitEventTimeout");
            __atomic_store_n(&SDL_WaitEventTimeout_next, next, __ATOMIC_RELEASE);
        }
    }
    if (atomic_load(&hb_fd) < 0)
        return next(ev, (uint64_t)(int64_t)ms);
    sdl_get_error_fn get_err = __atomic_load_n(&sdl_get_error_next, __ATOMIC_ACQUIRE);
    if (!get_err && !__atomic_load_n(&sdl_get_error_checked, __ATOMIC_ACQUIRE)) {
        get_err = (sdl_get_error_fn)beside((void *)next, "SDL_GetError");
        if (!get_err)
            get_err = (sdl_get_error_fn)sdl_find("SDL_GetError");
        if (get_err)
            __atomic_store_n(&sdl_get_error_next, get_err, __ATOMIC_RELEASE);
        __atomic_store_n(&sdl_get_error_checked, 1, __ATOMIC_RELEASE);
    }
    uint64_t end = ms < 0 ? 0 : now_us() + (uint64_t)ms * 1000u;
    int fast_zeros = 0;
    for (;;) {
        pumped();
        int32_t slice = WAIT_SLICE_MS;
        if (ms >= 0) {
            uint64_t t = now_us();
            slice = t >= end ? 0 : (end - t) / 1000u < WAIT_SLICE_MS ? (int32_t)((end - t) / 1000u) : WAIT_SLICE_MS;
        }
        uint64_t t0 = now_us();
        uint64_t r = next(ev, (uint64_t)(int64_t)slice);
        uint64_t t1 = now_us();
        if ((r & 0xff) || (ms >= 0 && t1 >= end))
            return r;
        /* SDL_WaitEventTimeout returns 0 on both timeout and error (e.g.
         * video subsystem uninitialized). A normal timeout sleeps for the
         * slice; an error returns right away with SDL_GetError() set (or
         * repeatedly without sleeping). */
        uint64_t elapsed_us = t1 >= t0 ? t1 - t0 : 0;
        if (slice >= 10 && elapsed_us < (uint64_t)slice * 500u) {
            const char *err = get_err ? get_err() : NULL;
            if (err && *err)
                return r;
        }
        if (slice > 0 && elapsed_us < (uint64_t)slice * 200u && ++fast_zeros >= 3)
            return r;
        if (elapsed_us >= (uint64_t)slice * 500u)
            fast_zeros = 0;
    }
}

EXPORT uint64_t SDL_WaitEventTimeout(uint64_t ev, uint64_t ms)
{
    return wait_sliced(ev, (int32_t)ms);
}

EXPORT uint64_t SDL_WaitEvent(uint64_t ev)
{
    return wait_sliced(ev, -1);
}

/* ── dlsym: a game that takes its present or SDL calls by name ─────────── */

/* A preloaded symbol stands in for a library's only where the dynamic
 * linker resolves the name: a program's own references, and
 * dlsym(RTLD_DEFAULT, ...). GLFW (Defold's window, and many a port's)
 * dlopen()s libEGL and takes eglSwapBuffers with dlsym(handle, ...), and
 * engines like Defold, PySDL2 and MonoGame dlopen() SDL with RTLD_LOCAL,
 * where neither the shim's symbol nor RTLD_NEXT reaches. So the shim takes
 * dlsym too, stores the library's target pointer atomically into the hook's
 * *_next slot, and returns the shim's own wrapper. Its own lookups,
 * RTLD_NEXT, go through to libc's. */
static const struct {
    const char *name;
    void *fn;
    void **next;
} HOOKS[] = {
    {"eglSwapBuffers", (void *)eglSwapBuffers, (void **)&eglSwapBuffers_next},
    {"SDL_GL_SwapWindow", (void *)SDL_GL_SwapWindow, (void **)&SDL_GL_SwapWindow_next},
    {"SDL_RenderPresent", (void *)SDL_RenderPresent, (void **)&SDL_RenderPresent_next},
    {"SDL_UpdateWindowSurface", (void *)SDL_UpdateWindowSurface, (void **)&SDL_UpdateWindowSurface_next},
    {"SDL_UpdateWindowSurfaceRects", (void *)SDL_UpdateWindowSurfaceRects,
     (void **)&SDL_UpdateWindowSurfaceRects_next},
    {"clock_gettime", (void *)clock_gettime, (void **)&clock_next},
    {"nanosleep", (void *)nanosleep, (void **)&nanosleep_next},
    {"poll", (void *)poll, (void **)&poll_next},
    {"SDL_CreateWindow", (void *)SDL_CreateWindow, (void **)&SDL_CreateWindow_next},
    {"SDL_OpenAudioDevice", (void *)SDL_OpenAudioDevice, (void **)&SDL_OpenAudioDevice_next},
    {"SDL_OpenAudio", (void *)SDL_OpenAudio, (void **)&SDL_OpenAudio_next},
    {"SDL_CloseAudioDevice", (void *)SDL_CloseAudioDevice, (void **)&SDL_CloseAudioDevice_next},
    {"SDL_CloseAudio", (void *)SDL_CloseAudio, (void **)&SDL_CloseAudio_next},
    {"SDL_QueueAudio", (void *)SDL_QueueAudio, (void **)&SDL_QueueAudio_next},
    {"SDL_OpenAudioDeviceStream", (void *)SDL_OpenAudioDeviceStream, (void **)&SDL_OpenAudioDeviceStream_next},
    {"SDL_PollEvent", (void *)SDL_PollEvent, (void **)&SDL_PollEvent_next},
    {"SDL_PumpEvents", (void *)SDL_PumpEvents, (void **)&SDL_PumpEvents_next},
    {"SDL_WaitEvent", (void *)SDL_WaitEvent, (void **)&SDL_WaitEvent_next},
    {"SDL_WaitEventTimeout", (void *)SDL_WaitEventTimeout, (void **)&SDL_WaitEventTimeout_next},
    {"wl_proxy_marshal_array_flags", (void *)wl_proxy_marshal_array_flags, (void **)&marshal_next},
    {"wl_proxy_destroy", (void *)wl_proxy_destroy, (void **)&proxy_destroy_next},
    {"wl_proxy_add_listener", (void *)wl_proxy_add_listener, (void **)&add_listener_next},
    {"wl_proxy_add_dispatcher", (void *)wl_proxy_add_dispatcher, (void **)&add_dispatcher_next},
    {"wl_proxy_get_listener", (void *)wl_proxy_get_listener, (void **)&get_listener_next},
    {"alcCreateContext", (void *)alcCreateContext, (void **)&alc_create_next},
    {"alcDestroyContext", (void *)alcDestroyContext, (void **)&alc_destroy_next},
    {"alcCloseDevice", (void *)alcCloseDevice, (void **)&alc_close_next},
};

EXPORT void *dlsym(void *handle, const char *name)
{
    dlsym_fn real_dlsym = get_libc_dlsym();
    if (in_egl_proc)
        return real_dlsym(handle, name);
    if (hide_shader_cache && handle != RTLD_NEXT &&
        strcmp(name, "eglSetBlobCacheFuncsANDROID") == 0)
        return NULL;
    void *p = real_dlsym(handle, name);
    if (!p || handle == RTLD_NEXT || handle == RTLD_DEFAULT)
        return p;
    void *vulkan = vulkan_dlsym(p, name);
    if (vulkan != p)
        return vulkan;
    void *shader = shader_cache_dlsym(p, name);
    if (shader != p)
        return shader;
    void *pulse = cm_pulse_hook(p, name);
    if (pulse != p)
        return pulse;
    for (size_t i = 0; i < sizeof HOOKS / sizeof HOOKS[0]; i++) {
        if (strcmp(HOOKS[i].name, name) != 0)
            continue;
        void *fn = HOOKS[i].fn ? HOOKS[i].fn : real_dlsym(RTLD_DEFAULT, name);
        if (!fn || fn == p)
            return p; /* the shim's own, or not the shim's at all */
        if (HOOKS[i].next) {
            void *expected = NULL;
            __atomic_compare_exchange_n(HOOKS[i].next, &expected, p, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE);
        }
        return fn;
    }
    return p;
}
#endif /* !COUCHMIX_VRAM_PORTABLE_TEST */
