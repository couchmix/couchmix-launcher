/* A one-byte save and a virtual SDL pad observed through the host's libretro ABI. */
#include "../../runtimes/libretro_abi.h"
#include <SDL.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>

static retro_input_state_t input;
static retro_input_poll_t poll;
static retro_video_refresh_t video;
static unsigned char sram;
static SDL_Joystick *pad;
static int index_of_pad, frame;
static Uint64 start;

void retro_init(void) {}
void retro_deinit(void) {}
unsigned retro_api_version(void) { return 1; }
void retro_set_environment(retro_environment_t cb) {}
void retro_set_audio_sample(retro_audio_sample_t cb) {}
void retro_set_audio_sample_batch(retro_audio_sample_batch_t cb) {}
void retro_set_video_refresh(retro_video_refresh_t cb) { video = cb; }
void retro_set_input_poll(retro_input_poll_t cb) { poll = cb; }
void retro_set_input_state(retro_input_state_t cb) { input = cb; }
void retro_get_system_info(struct retro_system_info *info) { info->need_fullpath = false; }
void retro_get_system_av_info(struct retro_system_av_info *av) {
    av->geometry = (struct retro_game_geometry){8, 8, 8, 8, 1};
    av->timing = (struct retro_system_timing){30, 48000};
}
bool retro_load_game(const struct retro_game_info *game) { return game->size == 1; }
void retro_unload_game(void) {}
void *retro_get_memory_data(unsigned id) { return &sram; }
size_t retro_get_memory_size(unsigned id) { return 1; }
void retro_run(void) {
    static uint16_t pixels[64];
    if (frame == 0) {
        start = SDL_GetTicks64();
        index_of_pad = SDL_JoystickAttachVirtual(SDL_JOYSTICK_TYPE_GAMECONTROLLER, 6, 16, 0);
        pad = SDL_JoystickOpen(index_of_pad);
        if (!pad || SDL_JoystickSetVirtualButton(pad, SDL_CONTROLLER_BUTTON_A, 1)) abort();
        ++sram;
    }
    if (frame == 5) {
        SDL_JoystickClose(pad);
        if (SDL_JoystickDetachVirtual(index_of_pad)) abort();
    }
    poll();
    if (frame == 3 || frame == 7)
        printf("frame %d button %d\n", frame, input(0, RETRO_DEVICE_JOYPAD, 0, RETRO_DEVICE_ID_JOYPAD_B));
    video(pixels, 8, 8, 16);
    if (frame++ == 30) {
        printf("elapsed %llu\n", (unsigned long long)(SDL_GetTicks64() - start));
        raise(SIGTERM);
    }
}
