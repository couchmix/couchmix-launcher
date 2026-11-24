/* Live-stream Home menu contract (COUCHMIX_LIVE_STREAM=1):
 *   - On S: emits S, emits periodic P every ~0.5s, keeps SDL_GL_SwapWindow /
 *     SDL_RenderPresent presenting without blocking, ramps SDL2 callback,
 *     SDL2 queued audio, and PulseAudio down to silence without stalling.
 *   - On R: emits R, ramps audio smoothly back in, resumes normal F heartbeats.
 *   - On Q: fades audio out cleanly and does not emit R.
 *
 *   make -C console/runner test */
#define _GNU_SOURCE
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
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
void SDL_RenderPresent(void *r);
uint32_t SDL_OpenAudioDevice(const char *d, int cap, const spec_t *want, spec_t *got, int changes);
int SDL_QueueAudio(uint32_t id, const void *data, uint32_t len);
void SDL_CloseAudioDevice(uint32_t id);
extern int stub_swaps, stub_queue_calls;
extern uint32_t stub_queue_last_len;
extern unsigned char stub_queue_last[];
extern audio_cb stub_cb;
extern void *stub_userdata;

typedef void (*free_fn)(void *);
int pa_stream_connect_playback(void *, const char *, const void *, int, const void *, void *);
int pa_stream_write(void *, const void *, size_t, free_fn, int64_t, int);
int pa_stream_disconnect(void *);
void *stub_pulse_stream(int, uint32_t, uint8_t, int);
extern _Atomic int stub_pulse_calls;
extern unsigned char stub_pulse_last[];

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
static char buf[16384];
static size_t have;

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

static int pulse_sample(size_t n)
{
    return (int16_t)((uint16_t)stub_pulse_last[n * 2] | (uint16_t)stub_pulse_last[n * 2 + 1] << 8);
}

static int game_cb_calls;
static void game_cb(void *ud, uint8_t *stream, int len)
{
    (void)ud;
    game_cb_calls++;
    float *s = (float *)stream;
    for (int i = 0; i < len / 4; i++)
        s[i] = 1.0f;
}

static void fill_s16(unsigned char *p, size_t bytes, int16_t v)
{
    for (size_t i = 0; i < bytes; i += 2) {
        p[i] = (unsigned char)((uint16_t)v & 255u);
        p[i + 1] = (unsigned char)((uint16_t)v >> 8);
    }
}

static int quit_playing(void)
{
    spec_t want = {.freq = 48000, .format = 0x8120, .channels = 2, .samples = 64, .callback = game_cb};
    spec_t got;
    SDL_OpenAudioDevice(NULL, 0, &want, &got, 0);
    void *pa = stub_pulse_stream(3, 1000, 2, 1);
    CHECK(pa_stream_connect_playback(pa, NULL, NULL, 0, NULL, NULL) == 0, "pa connect");

    SDL_GL_SwapWindow(NULL);
    float stream[128];
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 1 && stream[127] == 1.0f, "playing sdl2 cb");

    unsigned char pcm[256];
    fill_s16(pcm, sizeof pcm, 10000);
    CHECK(pa_stream_write(pa, pcm, sizeof pcm, NULL, 0, 0) == 0 && pulse_sample(0) == 10000,
          "playing pulse write");

    CHECK(write(ctl, "Q", 1) == 1, "write Q");
    usleep(80000);
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 2 && stream[0] == 1.0f && stream[127] == 0.0f,
          "quit faded sdl2 cb: %g .. %g", stream[0], stream[127]);
    stub_cb(stub_userdata, (uint8_t *)stream, sizeof stream);
    CHECK(game_cb_calls == 3 && stream[0] == 0.0f && stream[127] == 0.0f,
          "quit muted sdl2 cb");

    CHECK(pa_stream_write(pa, pcm, sizeof pcm, NULL, 0, 0) == 0 && pulse_sample(126) == 0,
          "quit faded pulse write");
    CHECK(pa_stream_write(pa, pcm, sizeof pcm, NULL, 0, 0) == 0 && pulse_sample(0) == 0,
          "quit silent pulse write");

    pa_stream_disconnect(pa);
    printf(fails ? "shim live stream test (quit-playing): %d failed\n"
                 : "shim live stream test (quit-playing): ok\n", fails);
    return fails != 0;
}

int main(int argc, char **argv)
{
    alarm(20);
    if (!getenv("COUCHMIX_HEARTBEAT_FD")) {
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
        setenv("COUCHMIX_SAVE_MAX", "0", 1);
        setenv("COUCHMIX_LIVE_STREAM", "1", 1);
        execv("/proc/self/exe", argv);
        return 2;
    }
    hb = atoi(getenv("TEST_HB_READ"));
    ctl = atoi(getenv("TEST_CTL_WRITE"));
    if (argc > 1 && strcmp(argv[1], "quit-playing") == 0)
        return quit_playing();

    /* Open SDL2 callback audio, SDL2 queued audio, and PulseAudio playback stream. */
    spec_t want_cb = {.freq = 48000, .format = 0x8120, .channels = 2, .samples = 64, .callback = game_cb};
    spec_t got_cb;
    uint32_t dev_cb = SDL_OpenAudioDevice(NULL, 0, &want_cb, &got_cb, 0);
    CHECK(dev_cb != 0, "opened cb device");

    spec_t want_q = {.freq = 48000, .format = 0x8010, .channels = 2, .samples = 64, .callback = NULL};
    spec_t got_q;
    uint32_t dev_q = SDL_OpenAudioDevice("queued", 0, &want_q, &got_q, 0);
    CHECK(dev_q != 0, "opened queued device");

    void *pa = stub_pulse_stream(3, 1000, 2, 1);
    CHECK(pa_stream_connect_playback(pa, NULL, NULL, 0, NULL, NULL) == 0, "pa connect");

    /* Normal streaming frames emit I then F. */
    SDL_GL_SwapWindow(NULL);
    SDL_RenderPresent(NULL);
    const char *l = line(1000);
    CHECK(strncmp(l, "I 1 0 ", 6) == 0, "first line %s", l);
    l = line(1000);
    CHECK(strncmp(l, "F 1 ", 4) == 0, "frame 1 %s", l);
    l = line(1000);
    CHECK(strncmp(l, "F 2 ", 4) == 0, "frame 2 %s", l);
    CHECK(stub_swaps == 2, "swaps %d", stub_swaps);

    float cb_buf[128];
    unsigned char pcm[256];
    fill_s16(pcm, sizeof pcm, 10000);
    stub_cb(stub_userdata, (uint8_t *)cb_buf, sizeof cb_buf);
    CHECK(game_cb_calls == 1 && cb_buf[127] == 1.0f, "sdl2 cb playing");
    CHECK(SDL_QueueAudio(dev_q, pcm, sizeof pcm) == 0 && stub_queue_calls == 1, "sdl2 queue playing");
    CHECK((int16_t)((uint16_t)stub_queue_last[0] | (uint16_t)stub_queue_last[1] << 8) == 10000,
          "sdl2 queue full volume");
    CHECK(pa_stream_write(pa, pcm, sizeof pcm, NULL, 0, 0) == 0 && pulse_sample(0) == 10000,
          "pulse playing");

    /* Send S (Home opened): S emitted, frames keep presenting without blocking! */
    CHECK(write(ctl, "S", 1) == 1, "write S");
    l = line(1000);
    CHECK(strncmp(l, "S 2 ", 4) == 0, "pause line %s", l);
    usleep(60000);

    /* Present 35 frames (~0.7s) while Home is open: none may block, no F lines,
     * and at least one P heartbeat must arrive. */
    int saw_p = 0, saw_f_while_paused = 0;
    for (int i = 0; i < 35; i++) {
        SDL_GL_SwapWindow(NULL);
        usleep(20000);
        for (;;) {
            const char *hb_line = line(0);
            if (!hb_line[0])
                break;
            if (hb_line[0] == 'P')
                saw_p++;
            else if (hb_line[0] == 'F')
                saw_f_while_paused++;
        }
    }
    CHECK(stub_swaps == 2 + 35, "frames continued presenting without blocking: %d", stub_swaps);
    CHECK(saw_p >= 1, "periodic P heartbeat emitted while paused: %d", saw_p);
    CHECK(saw_f_while_paused == 0, "no F emitted while paused: %d", saw_f_while_paused);

    /* Verify audio ramps down to silence and NEVER blocks in live-stream mode. */
    stub_cb(stub_userdata, (uint8_t *)cb_buf, sizeof cb_buf);
    CHECK(game_cb_calls == 2 && cb_buf[0] == 1.0f && cb_buf[127] == 0.0f,
          "sdl2 cb faded out: %g .. %g", cb_buf[0], cb_buf[127]);
    stub_cb(stub_userdata, (uint8_t *)cb_buf, sizeof cb_buf);
    CHECK(game_cb_calls == 3 && cb_buf[0] == 0.0f && cb_buf[127] == 0.0f,
          "sdl2 cb drains silently in live-stream mode: calls=%d sample=%g", game_cb_calls, cb_buf[0]);

    CHECK(SDL_QueueAudio(dev_q, pcm, sizeof pcm) == 0, "sdl2 queue fade write");
    int16_t q_last_end = (int16_t)((uint16_t)stub_queue_last[254] | (uint16_t)stub_queue_last[255] << 8);
    CHECK(q_last_end == 0, "sdl2 queue faded to 0: %d", q_last_end);
    CHECK(SDL_QueueAudio(dev_q, pcm, sizeof pcm) == 0, "sdl2 queue muted write");
    int16_t q_muted = (int16_t)((uint16_t)stub_queue_last[0] | (uint16_t)stub_queue_last[1] << 8);
    CHECK(q_muted == 0, "sdl2 queue silent while paused: %d", q_muted);

    /* PulseAudio: first write ramps down, subsequent writes return immediately with silence! */
    int calls_before = atomic_load(&stub_pulse_calls);
    CHECK(pa_stream_write(pa, pcm, sizeof pcm, NULL, 0, 0) == 0, "pulse fade-down");
    CHECK(pulse_sample(0) > 9000 && pulse_sample(126) == 0,
          "pulse ramped down: %d .. %d", pulse_sample(0), pulse_sample(126));
    CHECK(pa_stream_write(pa, pcm, sizeof pcm, NULL, 0, 0) == 0, "pulse non-blocking muted write 1");
    CHECK(pulse_sample(0) == 0 && pulse_sample(126) == 0, "pulse muted silence 1");
    CHECK(pa_stream_write(pa, pcm, sizeof pcm, NULL, 0, 0) == 0, "pulse non-blocking muted write 2");
    CHECK(pulse_sample(0) == 0 && pulse_sample(126) == 0, "pulse muted silence 2");
    CHECK(atomic_load(&stub_pulse_calls) == calls_before + 3, "pulse did not block producer");

    /* Opening a new SDL2 callback or queued audio device while already in Home pause (S)
     * must initialize muted/silent immediately and stay silent until R (Resume). */
    SDL_CloseAudioDevice(dev_q);
    SDL_CloseAudioDevice(dev_cb);
    dev_cb = SDL_OpenAudioDevice(NULL, 0, &want_cb, &got_cb, 0);
    CHECK(dev_cb != 0, "reopened cb device while paused");
    dev_q = SDL_OpenAudioDevice("queued", 0, &want_q, &got_q, 0);
    CHECK(dev_q != 0, "reopened queued device while paused");

    int calls_mid = game_cb_calls;
    stub_cb(stub_userdata, (uint8_t *)cb_buf, sizeof cb_buf);
    CHECK(game_cb_calls == calls_mid + 1 && cb_buf[0] == 0.0f && cb_buf[127] == 0.0f,
          "mid-pause opened sdl2 cb immediately silent: %g .. %g", cb_buf[0], cb_buf[127]);

    fill_s16(pcm, sizeof pcm, 10000);
    CHECK(SDL_QueueAudio(dev_q, pcm, sizeof pcm) == 0, "mid-pause opened sdl2 queue write");
    int16_t q_new_start = (int16_t)((uint16_t)stub_queue_last[0] | (uint16_t)stub_queue_last[1] << 8);
    int16_t q_new_end = (int16_t)((uint16_t)stub_queue_last[254] | (uint16_t)stub_queue_last[255] << 8);
    CHECK(q_new_start == 0 && q_new_end == 0,
          "mid-pause opened sdl2 queue immediately silent: %d .. %d", q_new_start, q_new_end);

    /* Send R (Resume): emits R, ramps audio back in, resumes F heartbeats. */
    CHECK(write(ctl, "R", 1) == 1, "write R");
    int saw_r = 0;
    for (int i = 0; i < 10; i++) {
        l = line(200);
        if (!l[0])
            break;
        if (l[0] == 'R') {
            saw_r = 1;
            break;
        }
    }
    CHECK(saw_r == 1, "resume R emitted");

    /* Audio ramps smoothly back in. */
    stub_cb(stub_userdata, (uint8_t *)cb_buf, sizeof cb_buf);
    CHECK(cb_buf[0] == 0.0f && cb_buf[127] == 1.0f, "sdl2 cb faded back in: %g .. %g", cb_buf[0], cb_buf[127]);
    CHECK(SDL_QueueAudio(dev_q, pcm, sizeof pcm) == 0, "sdl2 queue fade-in");
    int16_t q_in_start = (int16_t)((uint16_t)stub_queue_last[0] | (uint16_t)stub_queue_last[1] << 8);
    int16_t q_in_end = (int16_t)((uint16_t)stub_queue_last[254] | (uint16_t)stub_queue_last[255] << 8);
    CHECK(q_in_start == 0 && q_in_end == 10000, "sdl2 queue faded in: %d .. %d", q_in_start, q_in_end);
    CHECK(pa_stream_write(pa, pcm, sizeof pcm, NULL, 0, 0) == 0, "pulse fade-in");
    CHECK(pulse_sample(0) > 0 && pulse_sample(0) < 1000 && pulse_sample(78) == 10000,
          "pulse faded back in: %d .. %d", pulse_sample(0), pulse_sample(78));

    /* Normal F heartbeats resume. */
    SDL_GL_SwapWindow(NULL);
    l = line(1000);
    CHECK(strncmp(l, "F 38 ", 5) == 0, "F resumed after R: %s", l);

    /* S followed by Q (Disconnect from Home): stays silent, no R emitted. */
    CHECK(write(ctl, "S", 1) == 1, "write second S");
    l = line(1000);
    CHECK(l[0] == 'S', "second S line %s", l);
    usleep(60000);
    stub_cb(stub_userdata, (uint8_t *)cb_buf, sizeof cb_buf); /* ramp down */
    CHECK(write(ctl, "Q", 1) == 1, "write Q while paused");
    usleep(80000);
    int saw_r_after_q = 0;
    for (;;) {
        l = line(50);
        if (!l[0])
            break;
        if (l[0] == 'R')
            saw_r_after_q = 1;
    }
    CHECK(!saw_r_after_q, "no R after Q");
    stub_cb(stub_userdata, (uint8_t *)cb_buf, sizeof cb_buf);
    CHECK(cb_buf[0] == 0.0f && cb_buf[127] == 0.0f, "silent after Q");
    CHECK(pa_stream_write(pa, pcm, sizeof pcm, NULL, 0, 0) == 0 && pulse_sample(126) == 0,
          "pulse silent after Q");

    SDL_CloseAudioDevice(dev_q);
    SDL_CloseAudioDevice(dev_cb);
    pa_stream_disconnect(pa);

    printf(fails ? "shim live stream test: %d failed\n" : "shim live stream test: ok\n", fails);
    return fails != 0;
}
