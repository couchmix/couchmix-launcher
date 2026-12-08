/* Build with ../shim_pulse.c, -DCOUCHMIX_PULSE_TEST and libpulse-stub.so;
 * run without LD_PRELOAD.
 * Exercises producer gating, sample ramps, opaque-handle resolution and
 * PulseAudio buffer ownership independently of the runner's controls. */
#define _GNU_SOURCE
#include "../shim_pulse.h"
#include <dlfcn.h>
#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

typedef void (*free_fn)(void *);
typedef int (*write_fn)(void *, const void *, size_t, free_fn, int64_t, int);
int pa_stream_write(void *, const void *, size_t, free_fn, int64_t, int);
int pa_stream_disconnect(void *);
int pa_stream_begin_write(void *, void **, size_t *);
int pa_stream_cancel_write(void *);
int pa_stream_connect_playback(void *, const char *, const void *, int, const void *, void *);
void *stub_pulse_stream(int, uint32_t, uint8_t, int);
void stub_pulse_state(void *, int);
void stub_pulse_release(void);
extern _Atomic int stub_pulse_calls;
extern _Atomic int stub_pulse_queries;
extern int stub_pulse_fail_next, stub_pulse_defer_free;
extern int stub_pulse_fail_connect, stub_pulse_connect_calls;
extern int stub_pulse_last_seek, stub_pulse_last_copied;
extern int64_t stub_pulse_last_offset;
extern size_t stub_pulse_last_size;
extern unsigned char stub_pulse_last[];
extern const void *stub_pulse_original;

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: ", __LINE__); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

static void *playback_stream(int format, uint32_t rate, uint8_t channels)
{
    void *s = stub_pulse_stream(format, rate, channels, 1);
    CHECK(pa_stream_connect_playback(s, NULL, NULL, 0, NULL, NULL) == 0,
          "playback connection failed");
    return s;
}

static unsigned char samples[256]; /* 64 stereo frames: 64 ms at 1000 Hz */
static void fill(void *buf, size_t bytes)
{
    unsigned char *p = buf;
    for (size_t i = 0; i < bytes; i += 2) {
        p[i] = 10000 & 255;
        p[i + 1] = 10000 >> 8;
    }
}
static int sample(size_t n)
{
    return (int16_t)((uint16_t)stub_pulse_last[n * 2] | (uint16_t)stub_pulse_last[n * 2 + 1] << 8);
}
static int freed;
static void *owned;
static void free_original(void *p)
{
    CHECK(p == owned, "ownership callback received transformed buffer");
    freed++;
    free(p);
}

struct writer { void *stream; _Atomic int entered, done; int result; };
static void *write_thread(void *ptr)
{
    struct writer *w = ptr;
    atomic_store(&w->entered, 1);
    w->result = pa_stream_write(w->stream, samples, sizeof samples, NULL, 0, 0);
    atomic_store(&w->done, 1);
    return NULL;
}
static int wait_flag(_Atomic int *flag)
{
    for (int i = 0; i < 200; i++) {
        if (atomic_load(flag))
            return 1;
        usleep(1000);
    }
    return 0;
}

int main(int argc, char **argv)
{
    alarm(15); /* A producer left asleep on resume/quit is a failed test. */
    fill(samples, sizeof samples);
    stub_pulse_original = samples;
    void *stream = stub_pulse_stream(3, 1000, 2, 1);
    /* Inert preload: controls, stream queries, and copies stay inactive
     * until the runner explicitly enables this module. */
    cm_pulse_pause(1, 0);
    CHECK(pa_stream_write(stream, samples, sizeof samples, NULL, 0, 0) == 0 &&
          !stub_pulse_last_copied && sample(0) == 10000 && atomic_load(&stub_pulse_queries) == 0,
          "disabled helper changed audio or queried libpulse");
    cm_pulse_enable(1);
    CHECK(pa_stream_connect_playback(stream, NULL, NULL, 0, NULL, NULL) == 0,
          "initial playback connection failed");
    CHECK(pa_stream_write(stream, samples, sizeof samples, NULL, 12, 2) == 0, "playing write failed");
    CHECK(!stub_pulse_last_copied && sample(0) == 10000, "playing data was changed");
    CHECK(stub_pulse_last_offset == 12 && stub_pulse_last_seek == 2, "seek metadata changed");

    cm_pulse_pause(1, 0);
    CHECK(pa_stream_write(stream, samples, sizeof samples, NULL, 0, 0) == 0, "fade-down write failed");
    CHECK(sample(0) > 9000 && sample(0) < 10000, "fade did not start near original volume");
    CHECK(sample(0) == sample(1), "stereo channels faded at different rates");
    CHECK(sample(78) == 0 && sample(126) == 0, "40 ms fade did not reach silence");
    CHECK(samples[0] == (10000 & 255), "game buffer was modified");

    struct writer w = {.stream = stream};
    pthread_t thread;
    int before = atomic_load(&stub_pulse_calls);
    pthread_create(&thread, NULL, write_thread, &w);
    CHECK(wait_flag(&w.entered), "producer thread never started");
    usleep(20000);
    CHECK(!atomic_load(&w.done) && atomic_load(&stub_pulse_calls) == before, "paused producer advanced");
    cm_pulse_pause(0, 0);
    CHECK(wait_flag(&w.done), "resume did not release producer");
    pthread_join(thread, NULL);
    CHECK(w.result == 0 && sample(0) > 0 && sample(0) < 1000 && sample(78) == 10000,
          "resume did not fade up over 40 ms");

    cm_pulse_pause(1, 0);
    CHECK(pa_stream_write(stream, samples, sizeof samples, NULL, 0, 0) == 0,
          "fade before disabling failed");
    struct writer disabled = {.stream = stream};
    pthread_create(&thread, NULL, write_thread, &disabled);
    CHECK(wait_flag(&disabled.entered), "disabled producer never started");
    usleep(20000);
    CHECK(!atomic_load(&disabled.done), "producer was not paused before disabling");
    cm_pulse_enable(0);
    CHECK(wait_flag(&disabled.done), "disabling did not release producer");
    pthread_join(thread, NULL);
    CHECK(disabled.result == 0 && sample(0) == 10000 && !stub_pulse_last_copied,
          "disabled producer did not pass its buffer through");
    cm_pulse_enable(1);
    CHECK(pa_stream_connect_playback(stream, NULL, NULL, 0, NULL, NULL) == 0,
          "reenabled playback connection failed");
    CHECK(pa_stream_write(stream, samples, sizeof samples, NULL, 0, 0) == 0,
          "reenabled playing write failed");

#ifdef COUCHMIX_PULSE_TEST
    /* Failure to allocate a transformed buffer cannot unmute the game,
     * consume the input callback, or advance the fade before retrying. */
    cm_pulse_pause(1, 0);
    owned = malloc(sizeof samples);
    fill(owned, sizeof samples);
    before = atomic_load(&stub_pulse_calls);
    cm_pulse_test_fail_allocations(1);
    errno = 0;
    CHECK(pa_stream_write(stream, owned, sizeof samples, free_original, 0, 0) == -1 && errno == ENOMEM,
          "failed fade allocation was not reported");
    CHECK(atomic_load(&stub_pulse_calls) == before && freed == 0,
          "failed fade allocation forwarded full gain or consumed caller data");
    CHECK(pa_stream_write(stream, owned, sizeof samples, free_original, 0, 0) == 0 &&
          freed == 1 && sample(0) > 9000 && sample(126) == 0,
          "allocation retry did not preserve ownership and envelope");
    freed = 0;
    cm_pulse_pause(0, 0);
    CHECK(pa_stream_write(stream, samples, sizeof samples, NULL, 0, 0) == 0,
          "resume after allocation failure failed");

    void *untracked = stub_pulse_stream(3, 1000, 2, 1);
    cm_pulse_pause(1, 0);
    before = stub_pulse_connect_calls;
    cm_pulse_test_fail_allocations(1);
    errno = 0;
    CHECK(pa_stream_connect_playback(untracked, NULL, NULL, 0, NULL, NULL) == -1 && errno == ENOMEM &&
          stub_pulse_connect_calls == before, "failed stream allocation connected untracked playback");
    cm_pulse_test_fail_allocations(1);
    void *allocation = NULL;
    size_t allocation_size = sizeof samples;
    CHECK(pa_stream_begin_write(untracked, &allocation, &allocation_size) == -1 && allocation == NULL,
          "failed bookkeeping lent an untracked zero-copy buffer");
    stub_pulse_fail_connect = 1;
    CHECK(pa_stream_connect_playback(untracked, NULL, NULL, 0, NULL, NULL) == -15,
          "failed playback connection result changed");
    CHECK(pa_stream_write(untracked, samples, sizeof samples, NULL, 0, 0) == 0 &&
          !stub_pulse_last_copied, "failed connection was tracked as playback");
    CHECK(pa_stream_connect_playback(untracked, NULL, NULL, 0, NULL, NULL) == 0 &&
          pa_stream_write(untracked, samples, sizeof samples, NULL, 0, 0) == 0 && sample(126) == 0,
          "successful connection retry did not enable fading");
    cm_pulse_pause(0, 0);
#endif

    /* Failed writes do not advance the envelope or consume caller memory. */
    cm_pulse_pause(1, 0);
    owned = malloc(sizeof samples);
    fill(owned, sizeof samples);
    stub_pulse_fail_next = 1;
    CHECK(pa_stream_write(stream, owned, sizeof samples, free_original, 0, 0) == -17,
          "underlying write error was lost");
    CHECK(freed == 0, "failed write consumed caller ownership");
    stub_pulse_defer_free = 1;
    CHECK(pa_stream_write(stream, owned, sizeof samples, free_original, 0, 0) == 0,
          "retry failed");
    CHECK(freed == 0 && sample(0) > 9000, "retry advanced a failed envelope or released data early");
    stub_pulse_release();
    CHECK(freed == 1, "deferred original callback did not run exactly once");
    stub_pulse_defer_free = 0;
    cm_pulse_pause(0, 0);
    owned = malloc(sizeof samples);
    fill(owned, sizeof samples);
    CHECK(pa_stream_write(stream, owned, sizeof samples, free_original, 0, 0) == 0 && freed == 2,
          "synchronous ownership callback failed");

    /* Stereo/rate scaling: 40 ms at 2000 Hz is 80 frames, not 40 samples. */
    void *faster = playback_stream(3, 2000, 2);
    CHECK(pa_stream_write(faster, samples, sizeof samples, NULL, 0, 0) == 0, "second stream write failed");
    cm_pulse_pause(1, 0);
    CHECK(pa_stream_write(faster, samples, sizeof samples, NULL, 0, 0) == 0 && sample(126) > 1900,
          "fade ignored sample rate");
    CHECK(pa_stream_write(faster, samples, sizeof samples, NULL, 0, 0) == 0 && sample(30) == 0,
          "fade did not carry across buffers");

    void *record = stub_pulse_stream(3, 1000, 2, 2);
    CHECK(pa_stream_write(record, samples, sizeof samples, NULL, 0, 0) == -15,
          "record stream should reach original rejection, never pause");
    void *not_ready = playback_stream(3, 1000, 2);
    stub_pulse_state(not_ready, 1);
    CHECK(pa_stream_write(not_ready, samples, sizeof samples, NULL, 0, 0) == -15,
          "not-ready stream should reach original rejection");
    void *other_format = playback_stream(5, 1000, 2);
    CHECK(pa_stream_write(other_format, samples, sizeof samples, NULL, 0, 0) == 0 &&
          !stub_pulse_last_copied, "unsupported sample format was changed");
    CHECK(pa_stream_write(stream, samples, 3, NULL, 0, 0) == -22,
          "invalid frame size should reach original rejection");

    /* A begin_write buffer must retain its exact address and NULL callback. */
    void *zero = playback_stream(3, 1000, 2), *buf;
    size_t size = sizeof samples;
    CHECK(pa_stream_begin_write(zero, &buf, &size) == 0, "begin_write failed");
    fill(buf, size);
    stub_pulse_original = buf;
    CHECK(pa_stream_write(zero, buf, size, NULL, 0, 0) == 0 && !stub_pulse_last_copied,
          "zero-copy allocation was replaced");
    CHECK(pa_stream_begin_write(zero, &buf, &size) == 0 && pa_stream_cancel_write(zero) == 0,
          "cancel_write failed");
    stub_pulse_original = samples;
    CHECK(pa_stream_write(zero, samples, sizeof samples, NULL, 0, 0) == 0 && sample(126) == 0,
          "cancel_write left ordinary writes exempt from the fade");

    /* dlsym(handle) supplies the same real function to the wrapper. */
    if (argc > 1) {
        void *lib = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
        CHECK(lib != NULL, "cannot open local PulseAudio stub");
        if (lib) {
            void *resolved = dlsym(lib, "pa_stream_write");
            CHECK(cm_pulse_hook(resolved, "pa_stream_write") == (void *)pa_stream_write,
                  "handle lookup did not receive write wrapper");
            CHECK(cm_pulse_hook(resolved, "unrelated") == resolved, "unrelated lookup was changed");
            resolved = dlsym(lib, "pa_stream_connect_playback");
            CHECK(cm_pulse_hook(resolved, "pa_stream_connect_playback") == (void *)pa_stream_connect_playback,
                  "handle lookup did not receive connection wrapper");
            CHECK(dlsym(lib, "pa_stream_get_direction") == NULL,
                  "stub must not invent a libpulse direction getter");
            dlclose(lib);
        }
    }

    /* Quit releases a paused producer silently and cannot be undone by R. */
    struct writer q = {.stream = faster};
    pthread_create(&thread, NULL, write_thread, &q);
    CHECK(wait_flag(&q.entered), "quit producer never started");
    usleep(20000);
    CHECK(!atomic_load(&q.done), "quit producer was not paused");
    cm_pulse_pause(0, 1);
    CHECK(wait_flag(&q.done), "quit did not release producer");
    pthread_join(thread, NULL);
    CHECK(q.result == 0 && sample(0) == 0 && sample(126) == 0, "quit resumed audibly");
    cm_pulse_pause(0, 0);
    CHECK(pa_stream_write(faster, samples, sizeof samples, NULL, 0, 0) == 0 && sample(0) == 0,
          "resume after quit unmuted audio");
#ifdef COUCHMIX_PULSE_TEST
    before = atomic_load(&stub_pulse_calls);
    cm_pulse_test_fail_allocations(1);
    errno = 0;
    CHECK(pa_stream_write(faster, samples, sizeof samples, NULL, 0, 0) == -1 && errno == ENOMEM &&
          atomic_load(&stub_pulse_calls) == before, "muted allocation failure forwarded full-volume audio");
#endif
    int queries = atomic_load(&stub_pulse_queries);
    cm_pulse_enable(0);
    cm_pulse_pause(1, 1);
    CHECK(pa_stream_write(faster, samples, sizeof samples, NULL, 0, 0) == 0 &&
          sample(0) == 10000 && !stub_pulse_last_copied && atomic_load(&stub_pulse_queries) == queries,
          "disabled helper did not restore pass-through");
    CHECK(pa_stream_disconnect(stream) == 0 && pa_stream_disconnect(faster) == 0,
          "stream teardown failed");
    if (!fails)
        puts("PulseAudio shim tests passed");
    return !!fails;
}
