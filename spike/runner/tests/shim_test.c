/* The shim against the stub SDL: heartbeat lines, the pause, the audio
 * fade, the input guard and fullscreen.
 *   make -C spike/runner test */
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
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
extern int stub_swaps, stub_pumps, stub_flushes, stub_queue_up_a;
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

static int game_cb_calls;
static void game_cb(void *ud, uint8_t *stream, int len)
{
    game_cb_calls++;
    float *s = (float *)stream;
    for (int i = 0; i < len / 4; i++)
        s[i] = 1.0f;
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

    /* Fullscreen added to an SDL2 window. */
    SDL_CreateWindow("t", 0, 0, 640, 480, 0x2);
    CHECK(stub_window_flags == (0x2 | 0x1001), "window flags %#x", stub_window_flags);

    /* Audio: the shim wraps the game's callback. */
    spec_t want = {.freq = 48000, .format = 0x8120, .channels = 2, .samples = 64, .callback = game_cb};
    spec_t got;
    SDL_OpenAudioDevice(NULL, 0, &want, &got, 0);
    CHECK(stub_cb && stub_cb != game_cb, "callback not wrapped");
    CHECK(got.callback == game_cb, "the game sees its own callback");
    float stream[128];
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 1 && stream[127] == 1.0f, "playing: passed through");

    /* A controller with A held through the pause. */
    void *gc = SDL_GameControllerOpen(0);

    /* Pause: the next present stops in the shim. */
    write(ctl, "S", 1);
    usleep(50000);
    pthread_t t;
    pthread_create(&t, NULL, swap_thread, NULL);
    l = line(1000);
    CHECK(strncmp(l, "F 3 ", 4) == 0, "frame before the pause %s", l);
    l = line(1000);
    CHECK(strncmp(l, "S 3 ", 4) == 0, "pause line %s", l);
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 2 && stream[0] == 1.0f && stream[126] == 0.0f && stream[127] == 0.0f,
          "fading out: %g .. %g", stream[0], stream[127]);
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 2 && stream[0] == 0.0f, "muted: the game's callback isn't called");
    l = line(1500);
    CHECK(strncmp(l, "P 3 ", 4) == 0, "alive while paused %s", l);
    CHECK(stub_pumps > 0, "events pumped while paused");

    stub_buttons[0] = 1; /* A is down as it resumes */
    write(ctl, "R", 1);
    pthread_join(t, NULL);
    l = line(1000);
    CHECK(strncmp(l, "R 3 ", 4) == 0, "resume line %s", l);
    CHECK(stub_flushes == 1 && stub_flush_lo == 0x300 && stub_flush_hi == 0x8FF, "input flushed %d %#x-%#x",
          stub_flushes, stub_flush_lo, stub_flush_hi);
    CHECK(SDL_GameControllerGetButton(gc, 0) == 0, "A held through the pause reads as up");
    stub_queue_up_a = 1;
    uint8_t ev[56];
    CHECK(SDL_PollEvent(ev) == 0, "its up is dropped");
    stub_buttons[0] = 1;
    CHECK(SDL_GameControllerGetButton(gc, 0) == 1, "pressed again, it's real");
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 3 && stream[0] == 0.0f && stream[127] == 1.0f, "fading in: %g .. %g", stream[0],
          stream[127]);

    /* A quit lets a paused game go, with no R. */
    write(ctl, "S", 1);
    usleep(50000);
    pthread_create(&t, NULL, swap_thread, NULL);
    l = line(1000);
    l = line(1000);
    CHECK(l[0] == 'S', "paused again %s", l);
    write(ctl, "Q", 1);
    pthread_join(t, NULL);
    l = line(300);
    CHECK(l[0] == 0 || l[0] == 'P', "no R after a quit: %s", l);

    /* The supervisor gone: no reader on the heartbeat. A present mustn't
     * die of SIGPIPE (the next supervisor SIGTERMs the game to save it). */
    close(hb);
    SDL_GL_SwapWindow(NULL);
    SDL_GL_SwapWindow(NULL);
    CHECK(1, "unreachable if SIGPIPE killed it");

    printf(fails ? "shim test: %d failed\n" : "shim test: ok\n", fails);
    return fails != 0;
}
