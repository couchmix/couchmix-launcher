/* Fullscreen SDL3 windows and event wait results. */
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

void *SDL_CreateWindow(const char *title, int w, int h, uint64_t flags);
_Bool SDL_PollEvent(void *ev);
_Bool SDL_WaitEventTimeout(void *ev, int32_t ms);
extern int stub3_events, stub3_dirty_bool;
extern uint64_t stub3_window_flags;

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: ", __LINE__); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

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
    SDL_CreateWindow("t", 640, 480, 0x20);
    CHECK(stub3_window_flags == (0x20 | 0x1), "SDL3 window flags %#llx", (unsigned long long)stub3_window_flags);
    /* SDL3's bool through the pump hooks: an event, then none. */
    stub3_events = 1;
    CHECK(SDL_PollEvent(NULL) == 1, "an event");
    CHECK(SDL_PollEvent(NULL) == 0, "no event");
    stub3_events = 1;
    CHECK(SDL_WaitEventTimeout(NULL, 600) == 1, "waited for an event");
    CHECK(SDL_WaitEventTimeout(NULL, 300) == 0, "a wait that ends with none");
    printf(fails ? "shim3 test: %d failed\n" : "shim3 test: ok\n", fails);
    return fails != 0;
}
