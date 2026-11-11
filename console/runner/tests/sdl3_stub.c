/* A stand-in for libSDL3 with what the shim hooks or calls, for its SDL3
 * test. Named libSDL3-stub.so: the shim treats it as SDL3. */
#include <stdint.h>
#include <unistd.h>

uint64_t stub3_window_flags;
float stub3_gain[8] = {1, 1, 1, 1, 1, 1, 1, 1};
int stub3_paused[8], stub3_gain_sets;

void *SDL_CreateWindow(const char *title, int w, int h, uint64_t flags)
{
    stub3_window_flags = flags;
    return (void *)1;
}
uint32_t SDL_OpenAudioDevice(uint32_t devid, const void *spec) { return 3; }
void *SDL_OpenAudioDeviceStream(uint32_t devid, const void *spec, void *cb, void *ud) { return (void *)4; }
uint32_t SDL_GetAudioStreamDevice(void *stream) { return 4; }
void SDL_CloseAudioDevice(uint32_t id) {}
float SDL_GetAudioDeviceGain(uint32_t id) { return stub3_gain[id & 7]; }
_Bool SDL_SetAudioDeviceGain(uint32_t id, float g) { stub3_gain[id & 7] = g; stub3_gain_sets++; return 1; }
_Bool SDL_PauseAudioDevice(uint32_t id) { stub3_paused[id & 7] = 1; return 1; }
_Bool SDL_ResumeAudioDevice(uint32_t id) { stub3_paused[id & 7] = 0; return 1; }
_Bool SDL_AudioDevicePaused(uint32_t id) { return stub3_paused[id & 7]; }
_Bool SDL_GL_SwapWindow(void *w) { return 1; }
void SDL_PumpEvents(void) {}
_Bool SDL_HasEvent(uint32_t type) { return 0; }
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
    if (ms > 0)
        usleep((useconds_t)ms * 1000);
    return SDL_PollEvent(ev);
}

