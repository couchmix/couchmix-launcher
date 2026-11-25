/* PulseAudio's producer API, used by stock Godot's Linux audio driver.
 * Fade the samples the game writes, then stop the producer once the ramp
 * has been sent. Merely muting the sink would let music keep advancing.
 * Queued samples drain normally: this does not instantly silence a large
 * buffer already queued by a game. No libpulse call runs on our control
 * thread, and no application data or ownership callback is modified.
 *
 * The supported path is ready playback streams containing interleaved
 * S16LE, as Godot writes. Recording, upload, other formats and zero-copy
 * begin_write buffers pass through. No PulseAudio headers or link needed.
 */
#define _GNU_SOURCE
#include "shim_pulse.h"

#include <dlfcn.h>
#include <errno.h>
#include <pthread.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define EXPORT __attribute__((visibility("default")))
#define PULSE_S16LE 3
#define PULSE_READY 2
#define RAMP_MS 40

struct pulse_spec {
    int format;
    uint32_t rate;
    uint8_t channels;
};
typedef void (*free_fn)(void *);
typedef int (*write_fn)(void *, const void *, size_t, free_fn, int64_t, int);
typedef void *(*new_fn)(void *, const char *, const struct pulse_spec *, const void *);
typedef void *(*new_props_fn)(void *, const char *, const struct pulse_spec *, const void *, void *);
typedef int (*simple_fn)(void *);
typedef int (*begin_fn)(void *, void **, size_t *);
typedef int (*connect_fn)(void *, const char *, const void *, int, const void *, void *);
typedef const struct pulse_spec *(*spec_fn)(const void *);
typedef int (*query_fn)(const void *);

static write_fn write_next;
static new_fn new_next;
static new_props_fn new_props_next;
static simple_fn disconnect_next, cancel_next;
static begin_fn begin_next;
static connect_fn connect_next;

enum mode { PLAYING, PAUSED, QUIET };
static pthread_mutex_t pulse_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t pulse_cv = PTHREAD_COND_INITIALIZER;
static enum mode pulse_mode;
static int pulse_enabled;
static int pulse_live_stream;

static int enabled(void)
{
    return __atomic_load_n(&pulse_enabled, __ATOMIC_ACQUIRE);
}

#ifdef COUCHMIX_PULSE_TEST
static unsigned fail_allocations;
void cm_pulse_test_fail_allocations(unsigned count)
{
    __atomic_store_n(&fail_allocations, count, __ATOMIC_RELEASE);
}
#endif

static void *allocate(size_t bytes, int clear)
{
#ifdef COUCHMIX_PULSE_TEST
    unsigned count = __atomic_load_n(&fail_allocations, __ATOMIC_ACQUIRE);
    while (count)
        if (__atomic_compare_exchange_n(&fail_allocations, &count, count - 1, 0,
                                        __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            errno = ENOMEM;
            return NULL;
        }
#endif
    return clear ? calloc(1, bytes) : malloc(bytes);
}

struct envelope {
    float gain, target;
    uint64_t left;
};

struct stream {
    void *ptr;
    struct stream *next;
    struct envelope env;
    uint32_t rate;
    uint8_t channels;
    unsigned users;
    int dead, begin_write, playback;
};
static struct stream *streams;

static void *(*libc_dlsym)(void *, const char *);
static pthread_once_t resolver_once = PTHREAD_ONCE_INIT;
static void init_resolver(void)
{
    static const char *const versions[] = {"GLIBC_2.34", "GLIBC_2.17", "GLIBC_2.2.5", "GLIBC_2.0", NULL};
    for (int i = 0; versions[i]; i++) {
        libc_dlsym = (void *(*)(void *, const char *))dlvsym(RTLD_NEXT, "dlsym", versions[i]);
        if (libc_dlsym)
            return;
    }
    fprintf(stderr, "couchmix-shim: no dlsym for PulseAudio forwarding\n");
    abort();
}

/* libpulse may be RTLD_LOCAL (Godot's default use_sowrap build). Resolve
 * accessors beside the actual write function, not from a second library.
 * The dlsym wrapper passes these unhooked accessor names straight through. */
static void *beside(void *fn, const char *name)
{
    Dl_info info;
    if (!fn || !dladdr(fn, &info) || !info.dli_fname)
        return NULL;
    void *lib = dlopen(info.dli_fname, RTLD_LAZY | RTLD_NOLOAD);
    if (!lib)
        return NULL;
    pthread_once(&resolver_once, init_resolver);
    void *p = libc_dlsym(lib, name);
    dlclose(lib);
    return p;
}

static void *real(const char *name)
{
    pthread_once(&resolver_once, init_resolver);
    void *p = libc_dlsym(RTLD_NEXT, name);
    if (!p) {
        void *lib = dlopen("libpulse.so.0", RTLD_LAZY | RTLD_NOLOAD);
        if (lib) {
            p = libc_dlsym(lib, name);
            dlclose(lib);
        }
    }
    if (!p) {
        fprintf(stderr, "couchmix-shim: no %s to pass the call on to\n", name);
        abort();
    }
    return p;
}

static spec_fn sample_spec;
static query_fn stream_state;
static pthread_once_t queries_once = PTHREAD_ONCE_INIT;
static void init_queries(void)
{
    void *write = (void *)__atomic_load_n(&write_next, __ATOMIC_ACQUIRE);
    sample_spec = (spec_fn)beside(write, "pa_stream_get_sample_spec");
    stream_state = (query_fn)beside(write, "pa_stream_get_state");
}

/* Under pulse_mu. The write retains a node while sleeping or calling the
 * real function. Disconnect removes it but cannot free a waiting node. */
static struct stream *get_stream(void *ptr)
{
    for (struct stream *s = streams; s; s = s->next)
        if (s->ptr == ptr)
            return s;
    struct stream *s = allocate(sizeof *s, 1);
    if (s) {
        s->ptr = ptr;
        s->env.gain = s->env.target = 1.0f;
        s->next = streams;
        streams = s;
    }
    return s;
}

static void release_stream(struct stream *s)
{
    if (--s->users == 0 && s->dead)
        free(s);
}

static void forget_stream(void *ptr)
{
    pthread_mutex_lock(&pulse_mu);
    struct stream **link = &streams;
    while (*link && (*link)->ptr != ptr)
        link = &(*link)->next;
    if (*link) {
        struct stream *s = *link;
        *link = s->next;
        s->dead = 1;
        if (!s->users)
            free(s);
        pthread_cond_broadcast(&pulse_cv);
    }
    pthread_mutex_unlock(&pulse_mu);
}

void cm_pulse_pause(int pause, int quit)
{
    pthread_mutex_lock(&pulse_mu);
    /* A quit is terminal: a concurrent pause/resume must not unmute it. */
    if (enabled() && pulse_mode != QUIET)
        pulse_mode = quit ? QUIET : pause ? PAUSED : PLAYING;
    pthread_cond_broadcast(&pulse_cv);
    pthread_mutex_unlock(&pulse_mu);
}

void cm_pulse_set_live_stream(int live)
{
    pthread_mutex_lock(&pulse_mu);
    pulse_live_stream = !!live;
    pthread_cond_broadcast(&pulse_cv);
    pthread_mutex_unlock(&pulse_mu);
}

void cm_pulse_enable(int active)
{
    pthread_mutex_lock(&pulse_mu);
    __atomic_store_n(&pulse_enabled, !!active, __ATOMIC_RELEASE);
    if (!active) {
        pulse_mode = PLAYING;
        while (streams) {
            struct stream *s = streams;
            streams = s->next;
            s->dead = 1;
            if (!s->users)
                free(s);
        }
        pthread_cond_broadcast(&pulse_cv);
    }
    pthread_mutex_unlock(&pulse_mu);
}

/* libpulse may retain data until its free callback runs. Keep the game's
 * original ownership alongside our copy, including callbacks that run
 * synchronously inside pa_stream_write. A failed write consumes neither. */
struct copied_write {
    free_fn original_free;
    const void *original_data;
    unsigned char data[];
};

static void copied_free(void *data)
{
    struct copied_write *copy = (void *)((unsigned char *)data - offsetof(struct copied_write, data));
    if (copy->original_free)
        copy->original_free((void *)copy->original_data);
    free(copy);
}

static void ramp(struct envelope *env, unsigned char *out, const unsigned char *in,
                 size_t frames, unsigned channels)
{
    if (!env->left && env->gain == 0.0f) {
        memset(out, 0, frames * (size_t)channels * 2u);
        return;
    }
    for (size_t f = 0; f < frames; f++) {
        if (env->left) {
            env->gain += (env->target - env->gain) / env->left;
            if (--env->left == 0)
                env->gain = env->target;
        }
        for (unsigned c = 0; c < channels; c++, in += 2, out += 2) {
            int16_t sample = (int16_t)((uint16_t)in[0] | (uint16_t)in[1] << 8);
            int16_t scaled = (int16_t)(sample * env->gain);
            out[0] = (uint16_t)scaled & 255;
            out[1] = (uint16_t)scaled >> 8;
        }
    }
}

EXPORT int pa_stream_write(void *ptr, const void *data, size_t bytes, free_fn free_cb,
                           int64_t offset, int seek)
{
    write_fn next = __atomic_load_n(&write_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (write_fn)real("pa_stream_write");
        __atomic_store_n(&write_next, next, __ATOMIC_RELEASE);
    }
    if (!enabled())
        return next(ptr, data, bytes, free_cb, offset, seek);
    pthread_once(&queries_once, init_queries);
    if (!ptr || !data || !bytes || !sample_spec || !stream_state ||
        stream_state(ptr) != PULSE_READY)
        return next(ptr, data, bytes, free_cb, offset, seek);
    const struct pulse_spec *spec = sample_spec(ptr);
    if (!spec || spec->format != PULSE_S16LE || !spec->rate || !spec->channels ||
        bytes % (2u * spec->channels) || offset % (2u * spec->channels) || seek < 0 || seek > 3 ||
        bytes > SIZE_MAX - sizeof(struct copied_write))
        return next(ptr, data, bytes, free_cb, offset, seek);
    uint32_t rate = spec->rate;
    uint8_t channels = spec->channels;

    pthread_mutex_lock(&pulse_mu);
    if (!enabled()) {
        pthread_mutex_unlock(&pulse_mu);
        return next(ptr, data, bytes, free_cb, offset, seek);
    }
    struct stream *s = streams;
    while (s && s->ptr != ptr)
        s = s->next;
    if (!s || !s->playback) {
        pthread_mutex_unlock(&pulse_mu);
        return next(ptr, data, bytes, free_cb, offset, seek);
    }
    s->users++;
    if (s->begin_write) {
        pthread_mutex_unlock(&pulse_mu);
        int result = next(ptr, data, bytes, free_cb, offset, seek);
        pthread_mutex_lock(&pulse_mu);
        if (result >= 0)
            s->begin_write = 0;
        release_stream(s);
        pthread_mutex_unlock(&pulse_mu);
        return result;
    }
    /* Stop before accepting the next buffer, after the fade was queued.
     * Godot holds its own audio mutex here; resume/quit must wake this
     * producer before allowing the main thread to tear audio down.
     * In live-stream mode, never block the audio/decode producer: keep
     * forwarding silent buffers while paused. */
    while (!s->dead && !pulse_live_stream && pulse_mode == PAUSED && s->env.gain == 0.0f)
        pthread_cond_wait(&pulse_cv, &pulse_mu);
    if (s->dead) {
        release_stream(s);
        pthread_mutex_unlock(&pulse_mu);
        return next(ptr, data, bytes, free_cb, offset, seek);
    }
    struct envelope env = s->env;
    float target = pulse_mode == PLAYING ? 1.0f : 0.0f;
    if (env.target != target || s->rate != rate || s->channels != channels) {
        env.target = target;
        env.left = ((uint64_t)rate * RAMP_MS + 999) / 1000;
    }
    pthread_mutex_unlock(&pulse_mu);

    struct copied_write *copy = NULL;
    const void *write_data = data;
    free_fn write_free = free_cb;
    if (env.gain != 1.0f || env.target != 1.0f) {
        copy = allocate(sizeof *copy + bytes, 0);
        if (!copy) {
            pthread_mutex_lock(&pulse_mu);
            release_stream(s);
            pthread_mutex_unlock(&pulse_mu);
            errno = ENOMEM;
            return -1; /* no write, ownership transfer, or envelope advance */
        }
        copy->original_free = free_cb;
        copy->original_data = data;
        ramp(&env, copy->data, data, bytes / (2u * channels), channels);
        write_data = copy->data;
        /* No original callback means libpulse copies before returning,
         * so keep that behavior, and release our copy after the call. */
        write_free = free_cb ? copied_free : NULL;
    }
    int result = next(ptr, write_data, bytes, write_free, offset, seek);
    if (copy && (!free_cb || result < 0))
        free(copy);
    pthread_mutex_lock(&pulse_mu);
    if (result >= 0 && !s->dead) {
        s->env = env;
        s->rate = rate;
        s->channels = channels;
    }
    release_stream(s);
    pthread_mutex_unlock(&pulse_mu);
    return result;
}

EXPORT void *pa_stream_new(void *context, const char *name, const struct pulse_spec *spec, const void *map)
{
    new_fn next = __atomic_load_n(&new_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (new_fn)real("pa_stream_new");
        __atomic_store_n(&new_next, next, __ATOMIC_RELEASE);
    }
    void *s = next(context, name, spec, map);
    if (s && enabled())
        forget_stream(s); /* a new allocation may reuse an old stream's address */
    return s;
}

EXPORT void *pa_stream_new_with_proplist(void *context, const char *name, const struct pulse_spec *spec,
                                       const void *map, void *props)
{
    new_props_fn next = __atomic_load_n(&new_props_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (new_props_fn)real("pa_stream_new_with_proplist");
        __atomic_store_n(&new_props_next, next, __ATOMIC_RELEASE);
    }
    void *s = next(context, name, spec, map, props);
    if (s && enabled())
        forget_stream(s);
    return s;
}

EXPORT int pa_stream_disconnect(void *ptr)
{
    simple_fn next = __atomic_load_n(&disconnect_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (simple_fn)real("pa_stream_disconnect");
        __atomic_store_n(&disconnect_next, next, __ATOMIC_RELEASE);
    }
    int result = next(ptr);
    if (result >= 0 && enabled())
        forget_stream(ptr);
    return result;
}

/* PulseAudio has no public stream-direction getter. Track successful
 * playback connections instead, so recording and upload streams never
 * enter a producer wait. Godot's sowrap resolves this entry point too. */
EXPORT int pa_stream_connect_playback(void *ptr, const char *device, const void *attr,
                                     int flags, const void *volume, void *sync_stream)
{
    connect_fn next = __atomic_load_n(&connect_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (connect_fn)real("pa_stream_connect_playback");
        __atomic_store_n(&connect_next, next, __ATOMIC_RELEASE);
    }
    if (!enabled())
        return next(ptr, device, attr, flags, volume, sync_stream);
    pthread_mutex_lock(&pulse_mu);
    if (!enabled()) {
        pthread_mutex_unlock(&pulse_mu);
        return next(ptr, device, attr, flags, volume, sync_stream);
    }
    struct stream *s = get_stream(ptr);
    if (!s) {
        pthread_mutex_unlock(&pulse_mu);
        errno = ENOMEM;
        return -1; /* do not connect playback that we cannot track */
    }
    s->users++;
    pthread_mutex_unlock(&pulse_mu);
    int result = next(ptr, device, attr, flags, volume, sync_stream);
    pthread_mutex_lock(&pulse_mu);
    if (result >= 0 && !s->dead)
        s->playback = 1;
    release_stream(s);
    pthread_mutex_unlock(&pulse_mu);
    return result;
}

EXPORT int pa_stream_begin_write(void *ptr, void **data, size_t *bytes)
{
    begin_fn next = __atomic_load_n(&begin_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (begin_fn)real("pa_stream_begin_write");
        __atomic_store_n(&begin_next, next, __ATOMIC_RELEASE);
    }
    if (!enabled())
        return next(ptr, data, bytes);
    /* Reserve bookkeeping before libpulse lends a buffer. Otherwise an
     * allocation failure could leave an untracked zero-copy pointer that
     * a subsequent write incorrectly replaces with our own allocation. */
    pthread_mutex_lock(&pulse_mu);
    if (!enabled()) {
        pthread_mutex_unlock(&pulse_mu);
        return next(ptr, data, bytes);
    }
    struct stream *s = get_stream(ptr);
    if (!s) {
        pthread_mutex_unlock(&pulse_mu);
        errno = ENOMEM;
        return -1;
    }
    s->users++;
    pthread_mutex_unlock(&pulse_mu);
    int result = next(ptr, data, bytes);
    pthread_mutex_lock(&pulse_mu);
    if (result >= 0 && !s->dead)
        s->begin_write = 1;
    release_stream(s);
    pthread_mutex_unlock(&pulse_mu);
    return result;
}

EXPORT int pa_stream_cancel_write(void *ptr)
{
    simple_fn next = __atomic_load_n(&cancel_next, __ATOMIC_ACQUIRE);
    if (!next) {
        next = (simple_fn)real("pa_stream_cancel_write");
        __atomic_store_n(&cancel_next, next, __ATOMIC_RELEASE);
    }
    int result = next(ptr);
    if (result >= 0 && enabled()) {
        pthread_mutex_lock(&pulse_mu);
        for (struct stream *s = streams; s; s = s->next)
            if (s->ptr == ptr)
                s->begin_write = 0;
        pthread_mutex_unlock(&pulse_mu);
    }
    return result;
}

void *cm_pulse_hook(void *resolved, const char *name)
{
    if (!resolved)
        return resolved;
#define HOOK(symbol, slot, type) do { \
    if (strcmp(name, #symbol) == 0 && resolved != (void *)symbol) { \
        type expected = NULL; \
        if (__atomic_compare_exchange_n(&slot, &expected, (type)resolved, 0, __ATOMIC_RELEASE, __ATOMIC_ACQUIRE) || \
            expected == (type)resolved) \
            return (void *)symbol; \
        return resolved; \
    } \
} while (0)
    HOOK(pa_stream_write, write_next, write_fn);
    HOOK(pa_stream_new, new_next, new_fn);
    HOOK(pa_stream_new_with_proplist, new_props_next, new_props_fn);
    HOOK(pa_stream_disconnect, disconnect_next, simple_fn);
    HOOK(pa_stream_connect_playback, connect_next, connect_fn);
    HOOK(pa_stream_begin_write, begin_next, begin_fn);
    HOOK(pa_stream_cancel_write, cancel_next, simple_fn);
#undef HOOK
    return resolved;
}
