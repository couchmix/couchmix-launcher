/* The shim against a stub SDL3: fullscreen in SDL3's SDL_CreateWindow,
 * and a pause fading and pausing SDL3's audio devices, leaving alone one
 * the game had paused itself, once though two threads stop, and letting
 * them go silent for a quit.  make -C console/runner test */
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

void *SDL_CreateWindow(const char *title, int w, int h, uint64_t flags);
uint32_t SDL_OpenAudioDevice(uint32_t devid, const void *spec);
void *SDL_OpenAudioDeviceStream(uint32_t devid, const void *spec, void *cb, void *ud);
_Bool SDL_GL_SwapWindow(void *w);
_Bool SDL_PauseAudioDevice(uint32_t id);
_Bool SDL_PollEvent(void *ev);
_Bool SDL_WaitEventTimeout(void *ev, int32_t ms);
extern int stub3_events, stub3_dirty_bool;
extern uint64_t stub3_window_flags;
extern float stub3_gain[8];
extern int stub3_paused[8], stub3_gain_sets;

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: ", __LINE__); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

static void *swap(void *arg) { SDL_GL_SwapWindow(NULL); return NULL; }

static void send_ctl(int ctl, char cmd)
{
    CHECK(write(ctl, &cmd, 1) == 1, "write %c", cmd);
}

int main(int argc, char **argv)
{
    if (!getenv("COUCHMIX_HEARTBEAT_FD")) {
        int h[2], c[2];
        if (pipe(h) || pipe(c))
            return 2;
        char v[16];
        snprintf(v, sizeof v, "%d", h[1]);
        setenv("COUCHMIX_HEARTBEAT_FD", v, 1);
        snprintf(v, sizeof v, "%d", c[0]);
        setenv("COUCHMIX_CONTROL_FD", v, 1);
        snprintf(v, sizeof v, "%d", c[1]);
        setenv("TEST_CTL_WRITE", v, 1);
        setenv("COUCHMIX_FULLSCREEN", "1", 1);
        execv("/proc/self/exe", argv);
        return 2;
    }
    int ctl = atoi(getenv("TEST_CTL_WRITE"));
    if (argc > 1 && !strcmp(argv[1], "quit-playing")) {
        /* A quit while it plays: its gain ramped down at once, the device
         * left playing as the game closes; one the game paused untouched. */
        uint32_t d = SDL_OpenAudioDevice(0, NULL);
        SDL_OpenAudioDeviceStream(0, NULL, NULL, NULL);
        stub3_gain[4] = 0.5f;
        SDL_GL_SwapWindow(NULL);
        SDL_PauseAudioDevice(4);
        usleep(20000);
        send_ctl(ctl, 'Q');
        usleep(150000);
        CHECK(!stub3_paused[d] && stub3_gain[d] == 0.0f, "faded out, not paused: %d %g", stub3_paused[d],
              stub3_gain[d]);
        CHECK(stub3_paused[4] && stub3_gain[4] == 0.5f, "the game's own pause left alone: %g", stub3_gain[4]);
        printf(fails ? "shim3 test (quit while playing): %d failed\n" : "shim3 test (quit while playing): ok\n",
               fails);
        return fails != 0;
    }
    SDL_CreateWindow("t", 640, 480, 0x20);
    CHECK(stub3_window_flags == (0x20 | 0x1), "SDL3 window flags %#llx", (unsigned long long)stub3_window_flags);
    uint32_t a = SDL_OpenAudioDevice(0, NULL);
    SDL_OpenAudioDeviceStream(0, NULL, NULL, NULL);
    CHECK(a == 3, "the device id passed back: %u", a);
    stub3_gain[4] = 0.5f;
    SDL_GL_SwapWindow(NULL); /* the first frame starts the control thread */
    SDL_PauseAudioDevice(4); /* the game paused this one itself */
    stub3_dirty_bool = 1;    /* dirty upper bytes in rax/x0 on SDL3 _Bool returns */
    send_ctl(ctl, 'S');
    usleep(50000);
    pthread_t t;
    pthread_create(&t, NULL, swap, NULL);
    usleep(300000);
    CHECK(stub3_paused[3] && stub3_gain[3] == 0.0f, "paused after a fade: %d %g", stub3_paused[3], stub3_gain[3]);
    CHECK(stub3_paused[4] && stub3_gain[4] == 0.5f, "the game's own pause left alone: %g", stub3_gain[4]);
    send_ctl(ctl, 'R');
    pthread_join(t, NULL);
    CHECK(!stub3_paused[3] && stub3_gain[3] == 1.0f, "resumed at its gain: %d %g", stub3_paused[3], stub3_gain[3]);
    CHECK(stub3_paused[4], "still paused by the game");
    /* Two threads stop in the pause: the second mustn't take the device
     * the first paused for one the game paused itself. */
    send_ctl(ctl, 'S');
    usleep(50000);
    pthread_t t2;
    pthread_create(&t, NULL, swap, NULL);
    usleep(150000); /* the first one's fade is done */
    pthread_create(&t2, NULL, swap, NULL);
    usleep(200000);
    CHECK(stub3_paused[3] && stub3_gain[3] == 0.0f, "two threads, paused: %d %g", stub3_paused[3], stub3_gain[3]);
    send_ctl(ctl, 'R');
    pthread_join(t, NULL);
    pthread_join(t2, NULL);
    CHECK(!stub3_paused[3] && stub3_gain[3] == 1.0f, "two threads, resumed at its gain: %d %g", stub3_paused[3],
          stub3_gain[3]);
    /* SDL3's bool through the pump hooks: an event, then none. */
    stub3_events = 1;
    CHECK(SDL_PollEvent(NULL) == 1, "an event");
    CHECK(SDL_PollEvent(NULL) == 0, "no event");
    stub3_events = 1;
    CHECK(SDL_WaitEventTimeout(NULL, 600) == 1, "waited for an event");
    CHECK(SDL_WaitEventTimeout(NULL, 300) == 0, "a wait that ends with none");
    /* Let go for a quit (Q): resumed, its gain left at 0. Last: a quit is
     * for good. */
    send_ctl(ctl, 'S');
    usleep(50000);
    pthread_create(&t, NULL, swap, NULL);
    usleep(300000);
    CHECK(stub3_paused[3] && stub3_gain[3] == 0.0f, "paused for the quit: %d %g", stub3_paused[3], stub3_gain[3]);
    send_ctl(ctl, 'Q');
    pthread_join(t, NULL);
    CHECK(!stub3_paused[3] && stub3_gain[3] == 0.0f, "resumed silent for the quit: %d %g", stub3_paused[3],
          stub3_gain[3]);
    CHECK(stub3_paused[4] && stub3_gain[4] == 0.5f, "the game's own still left alone: %g", stub3_gain[4]);
    printf(fails ? "shim3 test: %d failed\n" : "shim3 test: ok\n", fails);
    return fails != 0;
}
