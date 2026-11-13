/* The shim against the stub SDL: heartbeat lines, the pause, the audio
 * fade, the input guard and fullscreen.
 *   make -C console/runner test */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

typedef void (*audio_cb)(void *, uint8_t *, int);
typedef struct {
    int freq;
    uint16_t format;
    uint8_t channels, silence;
    uint16_t samples, padding;
    uint32_t size;
    audio_cb callback;
    void *userdata;
} spec_t;

void SDL_GL_SwapWindow(void *w);
void *SDL_CreateWindow(const char *t, int x, int y, int w, int h, uint32_t flags);
uint32_t SDL_OpenAudioDevice(const char *d, int cap, const spec_t *want, spec_t *got, int changes);
void *SDL_GameControllerOpen(int i);
uint8_t SDL_GameControllerGetButton(void *gc, int b);
int SDL_PollEvent(void *ev);
int SDL_WaitEvent(void *ev);
int SDL_WaitEventTimeout(void *ev, int ms);
extern int stub_swaps, stub_pumps, stub_flushes, stub_queue_up_a, stub_events, stub_wait_longest;
extern int stub_wait_fail_immediate;
extern const char *stub_error;
extern uint32_t stub_flush_lo, stub_flush_hi, stub_window_flags;
extern audio_cb stub_cb;
extern void *stub_userdata;
extern uint8_t stub_buttons[32];

static int fails;
#define CHECK(c, ...)                                                                                            \
    do {                                                                                                         \
        if (!(c)) {                                                                                              \
            fails++;                                                                                             \
            fprintf(stderr, "FAIL %s:%d: ", __FILE__, __LINE__);                                                 \
            fprintf(stderr, __VA_ARGS__);                                                                        \
            fputc('\n', stderr);                                                                                 \
        }                                                                                                        \
    } while (0)

static int hb, ctl;
static char buf[8192];
static size_t have;

/* The next heartbeat line, waiting up to ms for it; "" on timeout. */
static const char *line(int ms)
{
    static char out[256];
    for (;;) {
        char *nl = memchr(buf, '\n', have);
        if (nl) {
            size_t n = (size_t)(nl - buf);
            memcpy(out, buf, n);
            out[n] = 0;
            memmove(buf, nl + 1, have - n - 1);
            have -= n + 1;
            return out;
        }
        struct pollfd p = {hb, POLLIN, 0};
        if (poll(&p, 1, ms) <= 0)
            return "";
        ssize_t r = read(hb, buf + have, sizeof buf - have);
        if (r <= 0)
            return "";
        have += (size_t)r;
    }
}

static void *swap_thread(void *arg)
{
    SDL_GL_SwapWindow(NULL);
    return NULL;
}

static void *poll_thread(void *arg)
{
    SDL_PollEvent(NULL);
    return NULL;
}

static int waited;
static void *wait_thread(void *arg)
{
    waited = SDL_WaitEvent(NULL);
    return NULL;
}

static int game_cb_calls;
static void game_cb(void *ud, uint8_t *stream, int len)
{
    game_cb_calls++;
    float *s = (float *)stream;
    for (int i = 0; i < len / 4; i++)
        s[i] = 1.0f;
}

/* A quit while the game plays: its callback's next buffer ramped down,
 * then silence, the callback still called (it may wait for its sound to
 * drain), as the game closes. */
static int quit_playing(void)
{
    spec_t want = {.freq = 48000, .format = 0x8120, .channels = 2, .samples = 64, .callback = game_cb};
    spec_t got;
    SDL_OpenAudioDevice(NULL, 0, &want, &got, 0);
    SDL_GL_SwapWindow(NULL);
    float stream[128];
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 1 && stream[127] == 1.0f, "playing");
    write(ctl, "Q", 1);
    usleep(50000);
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 2 && stream[0] == 1.0f && stream[126] == 0.0f && stream[127] == 0.0f,
          "faded out for the quit: %g .. %g", stream[0], stream[127]);
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 3 && stream[0] == 0.0f && stream[127] == 0.0f, "then quiet, still called: %d, %g",
          game_cb_calls, stream[0]);
    printf(fails ? "shim test (quit while playing): %d failed\n" : "shim test (quit while playing): ok\n", fails);
    return fails != 0;
}

int main(int argc, char **argv)
{
    if (!getenv("COUCHMIX_HEARTBEAT_FD")) {
        /* The shim reads its fds at load: set them, and start again. */
        int h[2], c[2];
        if (pipe(h) || pipe(c))
            return 2;
        char v[16];
        snprintf(v, sizeof v, "%d", h[1]);
        setenv("COUCHMIX_HEARTBEAT_FD", v, 1);
        snprintf(v, sizeof v, "%d", c[0]);
        setenv("COUCHMIX_CONTROL_FD", v, 1);
        snprintf(v, sizeof v, "%d", h[0]);
        setenv("TEST_HB_READ", v, 1);
        snprintf(v, sizeof v, "%d", c[1]);
        setenv("TEST_CTL_WRITE", v, 1);
        setenv("COUCHMIX_SAVE_MAX", "4096", 1);
        setenv("COUCHMIX_FULLSCREEN", "1", 1);
        execv("/proc/self/exe", argv);
        return 2;
    }
    hb = atoi(getenv("TEST_HB_READ"));
    ctl = atoi(getenv("TEST_CTL_WRITE"));
    if (argc > 1 && !strcmp(argv[1], "quit-playing"))
        return quit_playing();

    /* Frames: I before the first, then F with a count. */
    SDL_GL_SwapWindow(NULL);
    SDL_GL_SwapWindow(NULL);
    const char *l = line(1000);
    CHECK(strncmp(l, "I 1 4096 ", 9) == 0, "first line %s", l);
    l = line(1000);
    CHECK(strncmp(l, "F 1 ", 4) == 0, "frame line %s", l);
    l = line(1000);
    CHECK(strncmp(l, "F 2 ", 4) == 0, "frame line %s", l);
    CHECK(stub_swaps == 2, "swaps passed on: %d", stub_swaps);

    /* A present taken by name from the library's own handle (GLFW's way
     * to eglSwapBuffers) is the shim's wrapper, and still beats; any
     * other name is the library's own. */
    void *lib = dlopen("libSDL2-stub.so", RTLD_NOW | RTLD_NOLOAD);
    CHECK(lib != NULL, "the stub's handle: %s", dlerror());
    void (*by_name)(void *) = lib ? dlsym(lib, "SDL_GL_SwapWindow") : NULL;
    CHECK(by_name == SDL_GL_SwapWindow, "dlsym(handle) gives the library's own, not the shim's");
    CHECK(lib && dlsym(lib, "stub_swaps") == &stub_swaps, "another name isn't passed through");
    if (by_name)
        by_name(NULL);
    l = line(1000);
    CHECK(strncmp(l, "F 3 ", 4) == 0, "frame line after a present by name %s", l);
    CHECK(stub_swaps == 3, "the present by name passed on: %d", stub_swaps);

    /* Fullscreen added to an SDL2 window; a game's own left alone (its
     * mode, scaled to the screen). */
    SDL_CreateWindow("t", 0, 0, 640, 480, 0x2);
    CHECK(stub_window_flags == (0x2 | 0x1001), "window flags %#x", stub_window_flags);
    SDL_CreateWindow("t", 0, 0, 800, 600, 0x2 | 0x1);
    CHECK(stub_window_flags == (0x2 | 0x1), "the game's own fullscreen: %#x", stub_window_flags);

    /* Audio: the shim wraps the game's callback. */
    spec_t want = {.freq = 48000, .format = 0x8120, .channels = 2, .samples = 64, .callback = game_cb};
    spec_t got;
    SDL_OpenAudioDevice(NULL, 0, &want, &got, 0);
    CHECK(stub_cb && stub_cb != game_cb, "callback not wrapped");
    CHECK(got.callback == game_cb, "the game sees its own callback");
    float stream[128];
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 1 && stream[127] == 1.0f, "playing: passed through");

    /* Pause: the next present stops in the shim. */
    write(ctl, "S", 1);
    usleep(50000);
    pthread_t t;
    pthread_create(&t, NULL, swap_thread, NULL);
    l = line(1000);
    CHECK(strncmp(l, "F 4 ", 4) == 0, "frame before the pause %s", l);
    l = line(1000);
    CHECK(strncmp(l, "S 4 ", 4) == 0, "pause line %s", l);
    usleep(50000); /* the S line goes out just before the fade is set */
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 2 && stream[0] == 1.0f && stream[126] == 0.0f && stream[127] == 0.0f,
          "fading out: %g .. %g", stream[0], stream[127]);
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 2 && stream[0] == 0.0f, "muted: the game's callback isn't called");
    l = line(1500);
    CHECK(strncmp(l, "P 4 ", 4) == 0, "alive while paused %s", l);
    CHECK(stub_pumps > 0, "events pumped while paused");

    write(ctl, "R", 1);
    pthread_join(t, NULL);
    l = line(1000);
    CHECK(strncmp(l, "R 4 ", 4) == 0, "resume line %s", l);
    CHECK(stub_flushes == 0, "input isn't flushed: couchmix-input lets the pads go");
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 3 && stream[0] == 0.0f && stream[127] == 1.0f, "fading in: %g .. %g", stream[0],
          stream[127]);

    /* A still screen: nothing presented, events pumped: alive. */
    for (int i = 0; i < 60; i++) {
        SDL_PollEvent(NULL);
        usleep(20000);
    }
    l = line(300);
    CHECK(strncmp(l, "H 4 ", 4) == 0, "alive on a still screen: %s", l);
    l = line(300);
    CHECK(strncmp(l, "H 4 ", 4) == 0, "and still: %s", l);
    CHECK(stub_swaps == 4, "nothing presented for it: %d", stub_swaps);
    while (line(50)[0])
        ; /* a third, when Docker's sleeps run long (60 of them took 1.3 to 1.6 s) */

    /* A pause on a still screen takes effect in the pump, with no notice
     * frame though the game asked for one (there's no frame to give), and
     * the game can tell it came and went. */
    int (*notice)(int) = (int (*)(int))dlsym(RTLD_DEFAULT, "couchmix_pause_notice");
    unsigned (*pause_state)(void) = (unsigned (*)(void))dlsym(RTLD_DEFAULT, "couchmix_pause_state");
    CHECK(notice && pause_state && notice(1) == 1, "the pause notice, asked for");
    unsigned before = pause_state ? pause_state() : 0;
    write(ctl, "S", 1);
    usleep(150000);
    pthread_create(&t, NULL, poll_thread, NULL);
    l = line(1000);
    CHECK(strncmp(l, "S 4 ", 4) == 0, "paused in the pump: %s", l);
    CHECK(pause_state && pause_state() == (before | 1), "paused shows: %u", pause_state ? pause_state() : 0);
    l = line(1500);
    CHECK(strncmp(l, "P 4 ", 4) == 0, "alive while paused: %s", l);
    write(ctl, "R", 1);
    pthread_join(t, NULL);
    l = line(1000);
    CHECK(strncmp(l, "R 4 ", 4) == 0, "resumed from the pump: %s", l);
    CHECK(pause_state && pause_state() == before + 2, "one more resume: %u", pause_state ? pause_state() : 0);
    if (notice)
        notice(0);

    /* Waiting for ever is a quarter second at a time, alive. */
    pthread_create(&t, NULL, wait_thread, NULL);
    l = line(1500);
    CHECK(strncmp(l, "H 4 ", 4) == 0, "alive while it waits: %s", l);
    __atomic_store_n(&stub_events, 1, __ATOMIC_SEQ_CST);
    pthread_join(t, NULL);
    CHECK(waited == 1, "the event it waited for: %d", waited);
    CHECK(stub_wait_longest > 0 && stub_wait_longest <= 250, "waits of %d ms", stub_wait_longest);
    /* A timed wait ends on time, with no event. */
    stub_wait_longest = 0;
    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    int r = SDL_WaitEventTimeout(NULL, 700);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    long ms = (t1.tv_sec - t0.tv_sec) * 1000 + (t1.tv_nsec - t0.tv_nsec) / 1000000;
    CHECK(r == 0 && ms >= 650 && ms < 1000, "a 700 ms wait: %d after %ld ms", r, ms);
    CHECK(stub_wait_longest <= 250, "waits of %d ms", stub_wait_longest);
    /* A stale SDL_GetError() must not abort a normal timed wait early. */
    stub_error = "stale prior SDL error";
    clock_gettime(CLOCK_MONOTONIC, &t0);
    r = SDL_WaitEventTimeout(NULL, 300);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    ms = (t1.tv_sec - t0.tv_sec) * 1000 + (t1.tv_nsec - t0.tv_nsec) / 1000000;
    CHECK(r == 0 && ms >= 250, "stale SDL_GetError still waits full timeout: %d after %ld ms", r, ms);
    /* Immediate error in SDL_WaitEventTimeout (with or without SDL_GetError)
     * returns 0 cleanly without spinning forever in wait_sliced. */
    stub_error = "";
    stub_wait_fail_immediate = 1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    r = SDL_WaitEvent(NULL);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    ms = (t1.tv_sec - t0.tv_sec) * 1000 + (t1.tv_nsec - t0.tv_nsec) / 1000000;
    CHECK(r == 0 && ms < 200, "immediate SDL_WaitEvent error returns 0 quickly: %d after %ld ms", r, ms);
    stub_error = "";
    stub_wait_fail_immediate = 2;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    r = SDL_WaitEvent(NULL);
    clock_gettime(CLOCK_MONOTONIC, &t1);
    ms = (t1.tv_sec - t0.tv_sec) * 1000 + (t1.tv_nsec - t0.tv_nsec) / 1000000;
    CHECK(r == 0 && ms < 200, "immediate zero return without error string bails out: %d after %ld ms", r, ms);
    stub_wait_fail_immediate = 0;
    stub_error = "";
    while (line(50)[0])
        ; /* its H lines */

    /* A quit lets a paused game go, with no R. */
    write(ctl, "S", 1);
    usleep(50000);
    pthread_create(&t, NULL, swap_thread, NULL);
    l = line(1000);
    l = line(1000);
    CHECK(l[0] == 'S', "paused again %s", l);
    usleep(50000);
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream); /* the pause's fade: SDL calls on */
    CHECK(game_cb_calls == 4 && stream[127] == 0.0f, "faded out for the pause");
    write(ctl, "Q", 1);
    pthread_join(t, NULL);
    l = line(300);
    CHECK(l[0] == 0 || l[0] == 'P', "no R after a quit: %s", l);
    /* Its sound let go silent: the game's callback called (it may wait for
     * its sound to drain), nothing heard behind the Home menu. */
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 5 && stream[0] == 0.0f && stream[127] == 0.0f, "quiet after a quit: %d, %g .. %g",
          game_cb_calls, stream[0], stream[127]);

    /* The supervisor gone: no reader on the heartbeat. A present mustn't
     * die of SIGPIPE (the next supervisor SIGTERMs the game to save it). */
    close(hb);
    SDL_GL_SwapWindow(NULL);
    SDL_GL_SwapWindow(NULL);
    CHECK(1, "unreachable if SIGPIPE killed it");

    printf(fails ? "shim test: %d failed\n" : "shim test: ok\n", fails);
    return fails != 0;
}
