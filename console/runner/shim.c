/* couchmix-shim.so: preloaded into the engine the runner starts.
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
 *     went before). A thread reads it;
 *     the next present blocks while paused, or on a still screen the
 *     next event pump. SDL's events are pumped while it waits, so the
 *     game's Wayland connection stays drained, and an SDL_QUIT (SIGTERM)
 *     lets it go. Pads need nothing here: couchmix-input lets the game's
 *     pads go at a pause and passes on only what changes after.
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
 *
 * Without COUCHMIX_HEARTBEAT_FD it does nothing but pass the calls on,
 * give windows the app id in COUCHMIX_APP_ID if there is one, hide the
 * cursor with COUCHMIX_HIDE_CURSOR=1 and the scale with
 * COUCHMIX_HIDE_SCALE=1, clamp Vulkan memory heaps with
 * COUCHMIX_VRAM_BUDGET. */

#define _GNU_SOURCE
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>

#define EXPORT __attribute__((visibility("default")))

/* ── Vulkan physical-device heap clamping (COUCHMIX_VRAM_BUDGET) ───────── */

#define VK_MAX_MEMORY_TYPES 32
#define VK_MAX_MEMORY_HEAPS 16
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
#include <fcntl.h>
#include <link.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <ucontext.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#define SDL_WINDOW_FULLSCREEN 0x00000001u
#define SDL_WINDOW_FULLSCREEN_DESKTOP 0x00001001u


/* ── state ─────────────────────────────────────────────────────────────── */

static _Atomic int hb_fd = -1;
static int ctl_fd = -1;
static int fullscreen;
static const char *app_id; /* COUCHMIX_APP_ID: every window's, whatever the game asks */
static int hide_cursor;    /* COUCHMIX_HIDE_CURSOR=1: no pointer over the game */
static int hide_scale;     /* COUCHMIX_HIDE_SCALE=1: every output at scale 1, its logical size */
static uint64_t vram_budget; /* COUCHMIX_VRAM_BUDGET: max bytes per Vulkan heap; 0 disables */
static _Atomic uint64_t frame;
static _Atomic int started;
static uint64_t last_line_us; /* when a line last went out: the pump's clock */
static __thread int depth; /* a hooked call inside another counts once */

static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;
static int pause_wanted, quitting;
static unsigned pause_seq, active_pause_seq, done_seq;
static int stopped;          /* threads stopped in the pause (pause_here) */
static int pumper, resuming;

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
static uintptr_t game_load_bias;

static int executable_text(struct dl_phdr_info *info, size_t size, void *data)
{
    if (info->dlpi_name && *info->dlpi_name)
        return 0;
    game_load_bias = info->dlpi_addr;
    for (int i = 0; i < info->dlpi_phnum && game_text_count < 16; i++) {
        const ElfW(Phdr) *p = &info->dlpi_phdr[i];
        if (p->p_type != PT_LOAD || !(p->p_flags & PF_X))
            continue;
        game_text[game_text_count].begin = info->dlpi_addr + p->p_vaddr;
        game_text[game_text_count++].end = info->dlpi_addr + p->p_vaddr + p->p_memsz;
    }
    return 1;
}

#if defined(__aarch64__) || defined(__x86_64__)
static int crash_log_fd = -1;
/* Precompute the executable identity before installing the signal handlers.
 * A launcher can exec another ELF inside the same cart. */
static char crash_prefix[2200];
static size_t crash_prefix_len;

/* Collect executable-relative PCs only. Source lookup runs after exit against
 * this launch's ELF, outside the handler and the supervisor's main loop. */
static char *append_game_pc(char *out, uintptr_t pc)
{
    for (int i = 0; i < game_text_count; ++i) {
        if (pc < game_text[i].begin || pc >= game_text[i].end)
            continue;
        uintptr_t offset = pc - game_load_bias;
        *out++ = ' ';
        for (int shift = (int)sizeof(offset) * 8 - 4; shift >= 0; shift -= 4)
            *out++ = "0123456789abcdef"[(offset >> shift) & 15];
        break;
    }
    return out;
}

static void crash_trace(int signum, siginfo_t *info, void *context)
{
    ucontext_t *ctx = context;
#if defined(__aarch64__)
    uintptr_t pc = ctx->uc_mcontext.pc, fp = ctx->uc_mcontext.regs[29], sp = ctx->uc_mcontext.sp;
    uintptr_t lr = ctx->uc_mcontext.regs[30];
#else
    uintptr_t pc = ctx->uc_mcontext.gregs[REG_RIP], fp = ctx->uc_mcontext.gregs[REG_RBP];
    uintptr_t sp = ctx->uc_mcontext.gregs[REG_RSP];
#endif
    char line[sizeof crash_prefix + 512];
    memcpy(line, crash_prefix, crash_prefix_len);
    char *start = line + crash_prefix_len;
    char *end = append_game_pc(start, pc);
#if defined(__aarch64__)
    uintptr_t recorded_lr = 0;
    if (end == start && lr) {
        end = append_game_pc(end, lr - 1);
        if (end > start)
            recorded_lr = lr;
    }
#endif
    /* The kernel validates the source address on write. A corrupt frame or
     * a module without frame pointers ends the walk without another fault. */
    int fds[2];
    if (pipe(fds) == 0) {
        for (int i = 0; i < 24 && fp && fp >= sp && fp - sp < (32u << 20) &&
                                fp % sizeof(uintptr_t) == 0; ++i) {
            uintptr_t frame[2];
            if (write(fds[1], (const void *)fp, sizeof frame) != sizeof frame ||
                read(fds[0], frame, sizeof frame) != sizeof frame)
                break;
            if (frame[1]
#if defined(__aarch64__)
                && !(i == 0 && frame[1] == recorded_lr)
#endif
            )
                end = append_game_pc(end, frame[1] - 1);  /* the calling instruction */
            if (frame[0] <= fp)
                break;
            fp = frame[0];
        }
        close(fds[0]);
        close(fds[1]);
    }
    if (end > start) {
        *end++ = '\n';
        (void)!write(crash_log_fd, line, (size_t)(end - line));
    }
    /* SA_RESETHAND restored the default disposition. Redeliver even for
     * raise(SIGABRT), where returning would otherwise resume the game. */
    raise(signum);
}

static void install_crash_trace(void)
{
    /* The supervisor appends to a regular run log. Keep that descriptor if
     * the game closes stderr or redirects it into a pipe with no reader. */
    struct stat status;
    if (fstat(STDERR_FILENO, &status) < 0 || !S_ISREG(status.st_mode))
        return;
    crash_log_fd = fcntl(STDERR_FILENO, F_DUPFD_CLOEXEC, 3);
    if (crash_log_fd < 0)
        return;
    char executable[1024];
    ssize_t length = readlink("/proc/self/exe", executable, sizeof executable);
    int binary_fd = open("/proc/self/exe", O_RDONLY | O_CLOEXEC);
    if (binary_fd >= 0 && fstat(binary_fd, &status) == 0) {
        crash_prefix_len = snprintf(crash_prefix, sizeof crash_prefix,
                                    "\ncouchmix-executable: %llx %llx ",
                                    (unsigned long long)status.st_dev,
                                    (unsigned long long)status.st_ino);
        if (length > 5 && length < (ssize_t)sizeof executable && !memcmp(executable, "/app/", 5)) {
            for (ssize_t i = 5; i < length; ++i) {
                unsigned char byte = (unsigned char)executable[i];
                crash_prefix[crash_prefix_len++] = "0123456789abcdef"[byte >> 4];
                crash_prefix[crash_prefix_len++] = "0123456789abcdef"[byte & 15];
            }
        }
    }
    if (binary_fd >= 0)
        close(binary_fd);
    static const char marker[] = "\ncouchmix-backtrace:";
    memcpy(crash_prefix + crash_prefix_len, marker, sizeof marker - 1);
    crash_prefix_len += sizeof marker - 1;
    static char emergency_stack[64 * 1024];
    stack_t previous, emergency = {.ss_sp = emergency_stack, .ss_size = sizeof emergency_stack};
    if (sigaltstack(NULL, &previous) == 0 && (previous.ss_flags & SS_DISABLE))
        sigaltstack(&emergency, NULL);
    int fatal[] = {SIGSEGV, SIGBUS, SIGILL, SIGFPE, SIGABRT};
    struct sigaction action = {.sa_sigaction = crash_trace, .sa_flags = SA_SIGINFO | SA_RESETHAND | SA_ONSTACK};
    sigemptyset(&action.sa_mask);
    for (size_t i = 0; i < sizeof fatal / sizeof fatal[0]; ++i) {
        struct sigaction existing;
        if (sigaction(fatal[i], NULL, &existing) == 0 && existing.sa_handler == SIG_DFL)
            sigaction(fatal[i], &action, NULL);
    }
}
#endif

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
    if (envnum("COUCHMIX_DEV_TRACE", 0))
        setvbuf(stdout, NULL, _IOLBF, 0);
    atomic_store(&hb_fd, fd);
    atomic_store(&raw_clock_enabled, fd >= 0);
    ctl_fd = (int)envnum("COUCHMIX_CONTROL_FD", -1);
    fullscreen = envnum("COUCHMIX_FULLSCREEN", 0) == 1;
    const char *aid = getenv("COUCHMIX_APP_ID");
    app_id = aid && *aid ? strdup(aid) : NULL;
    hide_cursor = envnum("COUCHMIX_HIDE_CURSOR", 0) == 1;
    dl_iterate_phdr(executable_text, NULL);
#if defined(__aarch64__) || defined(__x86_64__)
    if (envnum("COUCHMIX_DEV_TRACE", 0))
        install_crash_trace();
#endif
    hide_scale = envnum("COUCHMIX_HIDE_SCALE", 0) == 1;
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
typedef void *(*raw6)(uint64_t, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t);

static int (*SDL_GL_SwapWindow_next)(void *);
static int (*SDL_RenderPresent_next)(void *);
static int (*SDL_UpdateWindowSurface_next)(void *);
static int (*SDL_UpdateWindowSurfaceRects_next)(void *, const void *, int);
static raw6 SDL_CreateWindow_next;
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
    };
    for (size_t i = 0; i < sizeof anchors / sizeof anchors[0]; i++) {
        if (anchors[i] && (p = beside(anchors[i], name)))
            return p;
    }
    return NULL;
}

/* ── the control thread ────────────────────────────────────────────────── */

static void *control(void *arg)
{
    char c;
    for (;;) {
        ssize_t n = read(ctl_fd, &c, 1);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            break; /* the supervisor is gone: the next one SIGTERMs the game */
        pthread_mutex_lock(&mu);
        if (c == 'S') {
            if (!pause_wanted && !quitting)
                pause_seq++;
            pause_wanted = 1;
        } else if (c == 'R')
            pause_wanted = 0;
        else if (c == 'Q') {
            quitting = 1, pause_wanted = 0;
        }
        pthread_cond_broadcast(&cv);
        pthread_mutex_unlock(&mu);
    }
    return NULL;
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
        pthread_mutex_unlock(&mu);
        return;
    }
    unsigned seq = pause_seq;
    int first = stopped++ == 0;
    if (first) {
        active_pause_seq = seq;
        raw_pause_start = raw_ns();
        atomic_store(&raw_clock_state, RAW_FROZEN | (raw_pause_start - raw_pause_total));
    }
    if (first) {
        pthread_mutex_unlock(&mu);
        beat('S', atomic_load(&frame), now_us());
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
    resuming = 1;
    pthread_mutex_unlock(&mu);
    if (pump)
        pump();
    if (!quit)
        beat('R', atomic_load(&frame), now_us());
    pthread_mutex_lock(&mu);
    resuming = 0;
    done_seq = seq;
    pthread_cond_broadcast(&cv);
    pthread_mutex_unlock(&mu);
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
            int n = snprintf(line, sizeof line, "I 1 0 %llu\n", (unsigned long long)now_us());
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
        } else {
            uint64_t f = atomic_fetch_add(&frame, 1) + 1;
            beat('F', f, now_us());
        }
        pthread_mutex_unlock(&mu);
    } else {
        uint64_t f = atomic_fetch_add(&frame, 1) + 1;
        beat('F', f, now_us());
    }
    pthread_mutex_lock(&mu);
    int p = pause_wanted && !quitting;
    pthread_mutex_unlock(&mu);
    if (p)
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

static struct {
    vk_get_proc instance, device;
    vk_present present;
    vk_create_swapchain create;
    vk_destroy_swapchain destroy;
    _Atomic(void *) mem_props, mem_props2, mem_props2_khr;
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
    if (!instance && !device && !present && !create && !destroy && !mem && !mem2 && !mem2_khr)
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
 * windows. The jail passes the console's XCURSOR_SIZE on to no one, and it
 * wouldn't do: a client draws its own cursor (GLFW, from libwayland-cursor's
 * built-in arrow when it finds no theme), or asks the compositor for a
 * shape (SDL 2.32 and 3, through cursor-shape-v1), which labwc draws from its
 * own. So the shim sends each wl_pointer.set_cursor with no surface, and each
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
#define SHAPE_DEVICE_DESTROY 0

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
    pthread_mutex_unlock(&mu);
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

static int poll_finish(int rc, int checkpoint)
{
    int saved_errno = errno;
    if (rc >= 0 && checkpoint)
        pumped();
    errno = saved_errno;
    return rc;
}

EXPORT int poll(struct pollfd *fds, nfds_t count, int timeout)
{
    poll_fn next = __atomic_load_n(&poll_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (poll_fn)real("poll");
        __atomic_store_n(&poll_next, next, __ATOMIC_RELEASE);
    }
    int checkpoint = timeout == 0 && main_loop_caller(__builtin_return_address(0));
    int rc = next(fds, count, timeout);
    return poll_finish(rc, checkpoint);
}

typedef int (*poll_chk_fn)(struct pollfd *, nfds_t, int, size_t);
static poll_chk_fn poll_chk_next;

EXPORT int __poll_chk(struct pollfd *fds, nfds_t count, int timeout, size_t fdslen)
{
    poll_chk_fn next = __atomic_load_n(&poll_chk_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (poll_chk_fn)real("__poll_chk");
        __atomic_store_n(&poll_chk_next, next, __ATOMIC_RELEASE);
    }
    int checkpoint = timeout == 0 && main_loop_caller(__builtin_return_address(0));
    int rc = next(fds, count, timeout, fdslen);
    return poll_finish(rc, checkpoint);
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
    {"__poll_chk", (void *)__poll_chk, (void **)&poll_chk_next},
    {"SDL_CreateWindow", (void *)SDL_CreateWindow, (void **)&SDL_CreateWindow_next},
    {"SDL_PollEvent", (void *)SDL_PollEvent, (void **)&SDL_PollEvent_next},
    {"SDL_PumpEvents", (void *)SDL_PumpEvents, (void **)&SDL_PumpEvents_next},
    {"SDL_WaitEvent", (void *)SDL_WaitEvent, (void **)&SDL_WaitEvent_next},
    {"SDL_WaitEventTimeout", (void *)SDL_WaitEventTimeout, (void **)&SDL_WaitEventTimeout_next},
    {"wl_proxy_marshal_array_flags", (void *)wl_proxy_marshal_array_flags, (void **)&marshal_next},
    {"wl_proxy_destroy", (void *)wl_proxy_destroy, (void **)&proxy_destroy_next},
    {"wl_proxy_add_listener", (void *)wl_proxy_add_listener, (void **)&add_listener_next},
    {"wl_proxy_add_dispatcher", (void *)wl_proxy_add_dispatcher, (void **)&add_dispatcher_next},
    {"wl_proxy_get_listener", (void *)wl_proxy_get_listener, (void **)&get_listener_next},
};

EXPORT void *dlsym(void *handle, const char *name)
{
    dlsym_fn real_dlsym = get_libc_dlsym();
    void *p = real_dlsym(handle, name);
    if (!p || handle == RTLD_NEXT || handle == RTLD_DEFAULT)
        return p;
    void *vulkan = vulkan_dlsym(p, name);
    if (vulkan != p)
        return vulkan;
    for (size_t i = 0; i < sizeof HOOKS / sizeof HOOKS[0]; i++) {
        if (strcmp(HOOKS[i].name, name) != 0)
            continue;
        void *fn = HOOKS[i].fn;
        if (fn == p)
            return p;
        void *expected = NULL;
        __atomic_compare_exchange_n(HOOKS[i].next, &expected, p, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE);
        return fn;
    }
    return p;
}
#endif /* !COUCHMIX_VRAM_PORTABLE_TEST */
