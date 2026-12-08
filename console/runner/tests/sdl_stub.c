/* A stand-in for libSDL2 with just what the shim hooks, for its test. It
 * records what it was called with, so the test can see what the shim
 * passed on. Named libSDL2-stub.so: the shim treats it as SDL2. */
#include <stdint.h>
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

int stub_swaps, stub_pumps, stub_flushes;
int stub_open_audio_calls, stub_close_audio_calls, stub_close_device_calls;
int stub_queue_calls;
uint32_t stub_queue_last_len;
unsigned char stub_queue_last[4096];
uint32_t stub_flush_lo, stub_flush_hi, stub_window_flags;
audio_cb stub_cb;
void *stub_userdata;
uint8_t stub_buttons[32];
int stub_queue_up_a; /* SDL_PollEvent returns an A up once */
const char *stub_error = "";
int stub_wait_fail_immediate;

const char *SDL_GetError(void) { return stub_error; }

void SDL_GL_SwapWindow(void *w) { stub_swaps++; }
void SDL_RenderPresent(void *r) { stub_swaps++; }
int SDL_UpdateWindowSurface(void *w) { stub_swaps++; return 0; }
int SDL_UpdateWindowSurfaceRects(void *w, const void *rects, int n) { stub_swaps++; return 0; }
void SDL_PumpEvents(void) { stub_pumps++; }
void SDL_FlushEvents(uint32_t lo, uint32_t hi) { stub_flushes++, stub_flush_lo = lo, stub_flush_hi = hi; }
void *SDL_CreateWindow(const char *t, int x, int y, int w, int h, uint32_t flags)
{
    stub_window_flags = flags;
    return (void *)1;
}

uint32_t SDL_OpenAudioDevice(const char *d, int cap, const spec_t *want, spec_t *got, int changes)
{
    if (got && want)
        *got = *want;
    if (want && !want->callback)
        return 3;
    stub_cb = want ? want->callback : 0;
    stub_userdata = want ? want->userdata : 0;
    return 2;
}
void SDL_CloseAudioDevice(uint32_t id) { if (id == 2) stub_cb = 0; stub_close_device_calls++; }
int SDL_QueueAudio(uint32_t id, const void *data, uint32_t len)
{
    (void)id;
    stub_queue_calls++;
    stub_queue_last_len = len;
    if (data && len) {
        uint32_t copy = len < sizeof stub_queue_last ? len : (uint32_t)sizeof stub_queue_last;
        memcpy(stub_queue_last, data, copy);
    }
    return 0;
}
int SDL_OpenAudio(spec_t *want, spec_t *got) { stub_open_audio_calls++; return -1; }
void SDL_CloseAudio(void) { stub_close_audio_calls++; }

void *SDL_GameControllerOpen(int i) { return (void *)(uintptr_t)(0x100 + i); }
void SDL_GameControllerClose(void *gc) {}
int32_t SDL_JoystickGetDeviceInstanceID(int i) { return 40 + i; }
uint8_t SDL_GameControllerGetButton(void *gc, int b) { return b < 32 ? stub_buttons[b] : 0; }

int SDL_PollEvent(void *ev)
{
    if (!stub_queue_up_a)
        return 0;
    stub_queue_up_a = 0;
    if (ev) {
        uint32_t *e = ev;
        memset(ev, 0, 56);
        e[0] = 0x652; /* SDL_CONTROLLERBUTTONUP */
        e[2] = 40;    /* which: the first controller */
        ((uint8_t *)ev)[12] = 0; /* button A */
    }
    return 1;
}

/* SDL_WaitEventTimeout: an event when the test has put one there, else a
 * wait of ms (-1: as long as the shim's longest slice). The longest wait
 * asked for is kept, to see the shim slice them. */
int stub_events, stub_wait_longest;
int SDL_WaitEventTimeout(void *ev, int ms)
{
    if (stub_wait_fail_immediate == 1) {
        stub_error = "Video subsystem has not been initialized";
        return 0;
    }
    if (stub_wait_fail_immediate == 2)
        return 0;
    if (ms > stub_wait_longest || ms < 0)
        stub_wait_longest = ms < 0 ? 1 << 30 : ms;
    for (int waited = 0;; waited += 10) {
        if (__atomic_load_n(&stub_events, __ATOMIC_SEQ_CST) > 0) {
            __atomic_fetch_sub(&stub_events, 1, __ATOMIC_SEQ_CST);
            return 1;
        }
        if (ms >= 0 && waited >= ms)
            return 0;
        usleep(10000);
    }
}
int SDL_WaitEvent(void *ev) { return SDL_WaitEventTimeout(ev, -1); }

