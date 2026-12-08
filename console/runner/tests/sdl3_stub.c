/* A stand-in for libSDL3 with what the shim hooks or calls, for its SDL3
 * test. Named libSDL3-stub.so: the shim treats it as SDL3. */
#include <stdint.h>
#include <unistd.h>

uint64_t stub3_window_flags;
float stub3_gain[8] = {1, 1, 1, 1, 1, 1, 1, 1};
int stub3_paused[8], stub3_gain_sets, stub3_closed_devices, stub3_pumps;
int stub3_dirty_bool, stub3_wait_fail;
const char *stub3_error = "";

const char *SDL_GetError(void) { return stub3_error; }

void *SDL_CreateWindow(const char *title, int w, int h, uint64_t flags)
{
    stub3_window_flags = flags;
    return (void *)1;
}
uint32_t SDL_OpenAudioDevice(uint32_t devid, const void *spec) { return 3; }
void *SDL_OpenAudioDeviceStream(uint32_t devid, const void *spec, void *cb, void *ud) { return (void *)4; }
uint32_t SDL_GetAudioStreamDevice(void *stream) { return 4; }
void SDL_CloseAudioDevice(uint32_t id) { stub3_closed_devices++; }
float SDL_GetAudioDeviceGain(uint32_t id) { return stub3_gain[id & 7]; }
_Bool SDL_SetAudioDeviceGain(uint32_t id, float g) { stub3_gain[id & 7] = g; stub3_gain_sets++; return 1; }
_Bool SDL_PauseAudioDevice(uint32_t id) { stub3_paused[id & 7] = 1; return 1; }
_Bool SDL_ResumeAudioDevice(uint32_t id) { stub3_paused[id & 7] = 0; return 1; }
/* SysV/AAPCS64 _Bool only defines the low byte of the return register:
 * populate dirty upper bytes when stub3_dirty_bool is set to verify callers
 * mask/type-narrow properly instead of reading 32/64-bit int. */
uint64_t SDL_AudioDevicePaused(uint32_t id)
{
    uint64_t hi = stub3_dirty_bool ? 0xdeadbeefdeadbe00ULL : 0ULL;
    return hi | (stub3_paused[id & 7] ? 1ULL : 0ULL);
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

