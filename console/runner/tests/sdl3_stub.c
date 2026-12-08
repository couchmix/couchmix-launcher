/* A stand-in for libSDL3 with what the shim hooks or calls, for its SDL3
 * test. Named libSDL3-stub.so: the shim treats it as SDL3. */
#include <stdint.h>
#include <unistd.h>

uint64_t stub3_window_flags;
int stub3_pumps;
int stub3_dirty_bool, stub3_wait_fail;
const char *stub3_error = "";

const char *SDL_GetError(void) { return stub3_error; }

void *SDL_CreateWindow(const char *title, int w, int h, uint64_t flags)
{
    stub3_window_flags = flags;
    return (void *)1;
}
_Bool SDL_GL_SwapWindow(void *w) { return 1; }
void SDL_PumpEvents(void) { stub3_pumps++; }
uint64_t SDL_HasEvent(uint32_t type)
{
    return stub3_dirty_bool ? 0xdeadbeefdeadbe00ULL : 0ULL;
}
int stub3_events;
_Bool SDL_PollEvent(void *ev)
{
    if (stub3_events > 0) {
        stub3_events--;
        return 1;
    }
    return 0;
}
_Bool SDL_WaitEventTimeout(void *ev, int32_t ms)
{
    if (stub3_wait_fail) {
        stub3_error = "Video subsystem has not been initialized";
        return 0;
    }
    if (ms > 0)
        usleep((useconds_t)ms * 1000);
    return SDL_PollEvent(ev);
}
_Bool SDL_WaitEvent(void *ev)
{
    return SDL_WaitEventTimeout(ev, -1);
}
