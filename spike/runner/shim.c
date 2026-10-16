/* couchmix-shim.so: preloaded into every game the runner starts
 * (docs/MILESTONE_021.md, "The runner contract").
 *
 * It is how the supervisor sees a native game, which links nothing of ours:
 *
 *   - a line on COUCHMIX_HEARTBEAT_FD after each frame the game presents
 *     (eglSwapBuffers, SDL_GL_SwapWindow, SDL_RenderPresent,
 *     SDL_UpdateWindowSurface[Rects]):
 *       I 1 <save max> <us>   once, before the first frame: loaded
 *       F <frame> <us>        a frame
 *       S <frame> <us>        paused (the frame loop stops here)
 *       P <frame> <us>        still paused, alive: every 0.5 s
 *       R <frame> <us>        resumed
 *     us is CLOCK_MONOTONIC in microseconds, the supervisor's clock.
 *   - a pause: COUCHMIX_CONTROL_FD carries one byte at a time from the
 *     supervisor, S (pause), R (resume), Q (quitting: let a paused game
 *     go, the SIGTERM is on its way). A thread reads it; the next present
 *     blocks while paused. SDL's events are pumped while it waits, so the
 *     game's Wayland connection and the pads stay drained, and the input
 *     that arrived is dropped when it resumes, with buttons still held
 *     from the pause masked until they're let go.
 *   - SDL audio callbacks faded out at a pause and in at the resume: a
 *     paused game's callback isn't called, and its device plays silence.
 *   - COUCHMIX_FULLSCREEN=1: SDL2 windows are made fullscreen.
 *
 * Without COUCHMIX_HEARTBEAT_FD it does nothing but pass the calls on. */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define EXPORT __attribute__((visibility("default")))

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
#define SDL_WINDOW_FULLSCREEN_DESKTOP 0x00001001u

/* Event types and the controller button event's layout (SDL2). */
#define SDL_FIRSTINPUT 0x300 /* SDL_KEYDOWN */
#define SDL_LASTINPUT 0x8FF  /* past SDL_MULTIGESTURE */
#define SDL_CONTROLLERBUTTONDOWN 0x651
#define SDL_CONTROLLERBUTTONUP 0x652
#define SDL_CONTROLLER_BUTTON_MAX 21
typedef struct {
    uint32_t type;
    uint32_t timestamp;
    int32_t which;
    uint8_t button;
    uint8_t state;
} sdl_cbutton_event;

/* ── state ─────────────────────────────────────────────────────────────── */

static int hb_fd = -1, ctl_fd = -1;
static long long save_max;
static int fullscreen;
static uint64_t frame;
static int started;
static __thread int depth; /* a hooked call inside another counts once */

static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv = PTHREAD_COND_INITIALIZER;
static int pause_wanted, quitting;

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
    if (r < 0 && errno == EPIPE) {
        hb_fd = -1;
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
    hb_fd = (int)envnum("COUCHMIX_HEARTBEAT_FD", -1);
    ctl_fd = (int)envnum("COUCHMIX_CONTROL_FD", -1);
    save_max = envnum("COUCHMIX_SAVE_MAX", 0);
    fullscreen = envnum("COUCHMIX_FULLSCREEN", 0) == 1;
}

static void *real(const char *name)
{
    void *p = dlsym(RTLD_NEXT, name);
    if (!p) {
        fprintf(stderr, "couchmix-shim: no %s to pass the call on to\n", name);
        abort();
    }
    return p;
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
        if (c == 'S')
            pause_wanted = 1;
        else if (c == 'R')
            pause_wanted = 0;
        else if (c == 'Q')
            quitting = 1, pause_wanted = 0;
        pthread_cond_broadcast(&cv);
        pthread_mutex_unlock(&mu);
    }
    return NULL;
}

/* ── audio: fades around a pause ───────────────────────────────────────── */

enum { PLAYING, FADING_OUT, MUTED, FADING_IN };

struct device {
    uint32_t id; /* 0: free */
    audio_cb cb;
    void *userdata;
    uint16_t format;
    uint8_t channels;
    uint8_t silence;
    _Atomic int state;
};

#define MAX_DEVICES 8
static struct device devices[MAX_DEVICES];
static pthread_mutex_t dev_mu = PTHREAD_MUTEX_INITIALIZER;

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
        memset(stream, d->silence, (size_t)len);
        return;
    }
    d->cb(d->userdata, stream, len);
    if (st == FADING_OUT) {
        ramp(d, stream, len, 0);
        atomic_store(&d->state, MUTED);
    } else if (st == FADING_IN) {
        ramp(d, stream, len, 1);
        atomic_store(&d->state, PLAYING);
    }
}

static struct device *wrap_spec(const sdl_audio_spec *desired, sdl_audio_spec *copy)
{
    if (hb_fd < 0 || !desired || !desired->callback)
        return NULL; /* inactive, or queued audio: SDL drains the queue */
    pthread_mutex_lock(&dev_mu);
    struct device *d = NULL;
    for (int i = 0; i < MAX_DEVICES && !d; i++)
        if (devices[i].cb == NULL)
            d = &devices[i];
    if (d) {
        d->cb = desired->callback;
        d->userdata = desired->userdata;
        d->format = desired->format;
        d->channels = desired->channels;
        d->silence = 0;
        atomic_store(&d->state, PLAYING);
        *copy = *desired;
        copy->callback = wrapped_cb;
        copy->userdata = d;
    }
    pthread_mutex_unlock(&dev_mu);
    return d;
}

static void opened(struct device *d, uint32_t id, const sdl_audio_spec *obtained)
{
    if (!d)
        return;
    if (!id) { /* the open failed: free the slot */
        d->cb = NULL;
        return;
    }
    d->id = id;
    if (obtained) {
        d->format = obtained->format;
        d->channels = obtained->channels;
        d->silence = obtained->silence;
    }
}

EXPORT uint32_t SDL_OpenAudioDevice(const char *device, int iscapture, const sdl_audio_spec *desired,
                                    sdl_audio_spec *obtained, int allowed_changes)
{
    static uint32_t (*next)(const char *, int, const sdl_audio_spec *, sdl_audio_spec *, int);
    if (!next)
        next = real("SDL_OpenAudioDevice");
    sdl_audio_spec copy;
    struct device *d = iscapture ? NULL : wrap_spec(desired, &copy);
    sdl_audio_spec got;
    uint32_t id = next(device, iscapture, d ? &copy : desired, obtained ? obtained : (d ? &got : NULL),
                       allowed_changes);
    opened(d, id, obtained ? obtained : (d ? &got : NULL));
    if (d && obtained) { /* the game sees its own callback in what it got */
        obtained->callback = d->cb;
        obtained->userdata = d->userdata;
    }
    return id;
}

EXPORT int SDL_OpenAudio(sdl_audio_spec *desired, sdl_audio_spec *obtained)
{
    static int (*next)(sdl_audio_spec *, sdl_audio_spec *);
    if (!next)
        next = real("SDL_OpenAudio");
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

EXPORT void SDL_CloseAudioDevice(uint32_t id)
{
    static void (*next)(uint32_t);
    if (!next)
        next = real("SDL_CloseAudioDevice");
    next(id); /* the callback is done once this returns */
    pthread_mutex_lock(&dev_mu);
    for (int i = 0; i < MAX_DEVICES; i++)
        if (devices[i].id == id)
            devices[i].id = 0, devices[i].cb = NULL;
    pthread_mutex_unlock(&dev_mu);
}

EXPORT void SDL_CloseAudio(void)
{
    static void (*next)(void);
    if (!next)
        next = real("SDL_CloseAudio");
    next();
    pthread_mutex_lock(&dev_mu);
    for (int i = 0; i < MAX_DEVICES; i++)
        if (devices[i].id == 1)
            devices[i].id = 0, devices[i].cb = NULL;
    pthread_mutex_unlock(&dev_mu);
}

static void audio_pause(int pause)
{
    pthread_mutex_lock(&dev_mu);
    for (int i = 0; i < MAX_DEVICES; i++) {
        struct device *d = &devices[i];
        if (!d->cb)
            continue;
        if (pause) {
            int want = PLAYING;
            if (!atomic_compare_exchange_strong(&d->state, &want, FADING_OUT)) {
                want = FADING_IN; /* resumed and paused before a callback */
                atomic_compare_exchange_strong(&d->state, &want, MUTED);
            }
        } else {
            int want = MUTED;
            if (!atomic_compare_exchange_strong(&d->state, &want, FADING_IN)) {
                want = FADING_OUT; /* paused and resumed before a callback */
                atomic_compare_exchange_strong(&d->state, &want, PLAYING);
            }
        }
    }
    pthread_mutex_unlock(&dev_mu);
}

/* ── input: buttons held through a pause ───────────────────────────────── */

/* Controllers the game opened, and the buttons held when it resumed, which
 * read as up until they're let go. */
#define MAX_PADS 16
static struct {
    void *gc;
    int32_t which;
    uint32_t masked;
} pads[MAX_PADS];
static pthread_mutex_t pad_mu = PTHREAD_MUTEX_INITIALIZER;

static uint8_t (*next_get_button)(void *, int);

EXPORT void *SDL_GameControllerOpen(int index)
{
    static void *(*next)(int);
    static int32_t (*instance)(int);
    if (!next)
        next = real("SDL_GameControllerOpen");
    void *gc = next(index);
    if (gc && hb_fd >= 0) {
        if (!instance)
            instance = dlsym(RTLD_NEXT, "SDL_JoystickGetDeviceInstanceID");
        pthread_mutex_lock(&pad_mu);
        for (int i = 0; i < MAX_PADS; i++)
            if (!pads[i].gc || pads[i].gc == gc) {
                pads[i].gc = gc, pads[i].which = instance ? instance(index) : -1, pads[i].masked = 0;
                break;
            }
        pthread_mutex_unlock(&pad_mu);
    }
    return gc;
}

EXPORT void SDL_GameControllerClose(void *gc)
{
    static void (*next)(void *);
    if (!next)
        next = real("SDL_GameControllerClose");
    pthread_mutex_lock(&pad_mu);
    for (int i = 0; i < MAX_PADS; i++)
        if (pads[i].gc == gc)
            pads[i].gc = NULL;
    pthread_mutex_unlock(&pad_mu);
    next(gc);
}

EXPORT uint8_t SDL_GameControllerGetButton(void *gc, int button)
{
    if (!next_get_button)
        next_get_button = real("SDL_GameControllerGetButton");
    uint8_t down = next_get_button(gc, button);
    if (button < 0 || button >= 32)
        return down;
    pthread_mutex_lock(&pad_mu);
    for (int i = 0; i < MAX_PADS; i++)
        if (pads[i].gc == gc && (pads[i].masked >> button & 1)) {
            if (!down)
                pads[i].masked &= ~(1u << button); /* let go: real again */
            down = 0;
        }
    pthread_mutex_unlock(&pad_mu);
    return down;
}

/* Drops the up of a masked button (its down was dropped at the resume). */
static int masked_up(const void *ev)
{
    const sdl_cbutton_event *e = ev;
    if (e->type != SDL_CONTROLLERBUTTONUP || e->button >= 32)
        return 0;
    int hit = 0;
    pthread_mutex_lock(&pad_mu);
    for (int i = 0; i < MAX_PADS; i++)
        if (pads[i].gc && pads[i].which == e->which && (pads[i].masked >> e->button & 1)) {
            pads[i].masked &= ~(1u << e->button);
            hit = 1;
        }
    pthread_mutex_unlock(&pad_mu);
    return hit;
}

EXPORT int SDL_PollEvent(void *ev)
{
    static int (*next)(void *);
    if (!next)
        next = real("SDL_PollEvent");
    for (;;) {
        int got = next(ev);
        if (!got || !ev || !masked_up(ev))
            return got;
    }
}

static void mask_held(void)
{
    if (!next_get_button)
        next_get_button = dlsym(RTLD_NEXT, "SDL_GameControllerGetButton");
    if (!next_get_button)
        return;
    pthread_mutex_lock(&pad_mu);
    for (int i = 0; i < MAX_PADS; i++) {
        if (!pads[i].gc)
            continue;
        pads[i].masked = 0;
        for (int b = 0; b < SDL_CONTROLLER_BUTTON_MAX; b++)
            if (next_get_button(pads[i].gc, b))
                pads[i].masked |= 1u << b;
    }
    pthread_mutex_unlock(&pad_mu);
}

/* ── the pause ─────────────────────────────────────────────────────────── */

#define SDL_QUIT_EVENT 0x100

static void pause_here(void)
{
    void (*pump)(void) = dlsym(RTLD_NEXT, "SDL_PumpEvents");
    void (*flush)(uint32_t, uint32_t) = dlsym(RTLD_NEXT, "SDL_FlushEvents");
    int (*has_event)(uint32_t) = dlsym(RTLD_NEXT, "SDL_HasEvent");
    beat('S', frame, now_us());
    audio_pause(1);
    uint64_t last = now_us();
    pthread_mutex_lock(&mu);
    while (pause_wanted && !quitting) {
        struct timespec until;
        clock_gettime(CLOCK_REALTIME, &until);
        until.tv_nsec += 100 * 1000000L;
        if (until.tv_nsec >= 1000000000L)
            until.tv_sec++, until.tv_nsec -= 1000000000L;
        pthread_cond_timedwait(&cv, &mu, &until);
        pthread_mutex_unlock(&mu);
        if (pump)
            pump();
        /* SIGTERM to a paused SDL game: SDL's handler queues SDL_QUIT,
         * which the game can only see once it's let go. */
        if (has_event && has_event(SDL_QUIT_EVENT)) {
            pthread_mutex_lock(&mu);
            quitting = 1;
            break;
        }
        if (now_us() - last >= 500000) {
            last = now_us();
            beat('P', frame, last);
        }
        pthread_mutex_lock(&mu);
    }
    int quit = quitting;
    pthread_mutex_unlock(&mu);
    if (pump)
        pump();
    if (flush)
        flush(SDL_FIRSTINPUT, SDL_LASTINPUT);
    mask_held();
    audio_pause(0);
    if (!quit)
        beat('R', frame, now_us());
}

static void presented(void)
{
    if (hb_fd < 0)
        return;
    if (!started) {
        started = 1;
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
    }
    frame++;
    beat('F', frame, now_us());
    pthread_mutex_lock(&mu);
    int p = pause_wanted && !quitting;
    pthread_mutex_unlock(&mu);
    if (p)
        pause_here();
}

/* ── the presents ──────────────────────────────────────────────────────── */

/* Each passes the call on and returns what it returned: SDL2's void and
 * SDL3's bool both come back in the return register. */
#define PRESENT(ret, name, params, args)                                                                          \
    EXPORT ret name params                                                                                       \
    {                                                                                                            \
        static ret(*next) params;                                                                                \
        if (!next)                                                                                               \
            next = real(#name);                                                                                  \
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

/* ── fullscreen ────────────────────────────────────────────────────────── */

EXPORT void *SDL_CreateWindow(const char *title, int x, int y, int w, int h, uint32_t flags)
{
    static void *(*next)(const char *, int, int, int, int, uint32_t);
    static int sdl2 = -1;
    if (!next)
        next = real("SDL_CreateWindow");
    if (sdl2 < 0) {
        /* SDL3's SDL_CreateWindow takes (title, w, h, flags): only SDL2's
         * arguments are touched. */
        Dl_info info;
        sdl2 = dladdr((void *)next, &info) && info.dli_fname && strstr(info.dli_fname, "libSDL2") != NULL;
    }
    if (fullscreen && sdl2)
        flags |= SDL_WINDOW_FULLSCREEN_DESKTOP;
    return next(title, x, y, w, h, flags);
}
