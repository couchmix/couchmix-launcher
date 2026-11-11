/* hello_sdl3: a bar moving across the screen through SDL3's renderer and a
 * quiet 330 Hz tone through SDL_OpenAudioDeviceStream: proof that SDL3
 * games run (the shim's SDL3 hooks: the present, the window, the audio
 * stream's pause).
 *
 *   --uncapped    present without waiting for vsync
 *
 * Lines:
 *   hello_sdl3: init
 *   hello_sdl3: SDL N.N.N
 *   hello_sdl3: alive frame=N    every 60 frames
 *   hello_sdl3: quit frame=N
 */
#include <SDL3/SDL.h>
#include <math.h>
#include <stdio.h>
#include <string.h>

#define W 320
#define H 180
#define RATE 48000

static double phase;

/* SDL asks for more when the stream runs low: a quiet sine, as much as it
 * wants. */
static void feed(void *userdata, SDL_AudioStream *stream, int additional, int total)
{
    (void)userdata;
    (void)total;
    float buf[512];
    int frames = additional / (int)(2 * sizeof(float));
    while (frames > 0) {
        int n = frames < 256 ? frames : 256;
        for (int i = 0; i < n; i++) {
            float v = (float)(sin(phase) * 0.05);
            buf[2 * i] = buf[2 * i + 1] = v;
            phase += 2.0 * M_PI * 330.0 / RATE;
            if (phase >= 2.0 * M_PI)
                phase -= 2.0 * M_PI;
        }
        SDL_PutAudioStreamData(stream, buf, n * (int)(2 * sizeof(float)));
        frames -= n;
    }
}

int main(int argc, char **argv)
{
    int uncapped = 0;
    for (int i = 1; i < argc; i++)
        if (!strcmp(argv[i], "--uncapped"))
            uncapped = 1;
    setvbuf(stdout, NULL, _IOLBF, 0);
    printf("hello_sdl3: init\n");
    if (!SDL_Init(SDL_INIT_VIDEO)) {
        printf("hello_sdl3: no video: %s\n", SDL_GetError());
        return 3;
    }
    int v = SDL_GetVersion();
    printf("hello_sdl3: SDL %d.%d.%d\n", SDL_VERSIONNUM_MAJOR(v), SDL_VERSIONNUM_MINOR(v), SDL_VERSIONNUM_MICRO(v));
    SDL_Window *win = SDL_CreateWindow("hello_sdl3", W * 4, H * 4, SDL_WINDOW_RESIZABLE);
    SDL_Renderer *r = win ? SDL_CreateRenderer(win, NULL) : NULL;
    if (!r) {
        printf("hello_sdl3: no renderer: %s\n", SDL_GetError());
        return 3;
    }
    SDL_SetRenderVSync(r, uncapped ? 0 : 1);
    SDL_SetRenderLogicalPresentation(r, W, H, SDL_LOGICAL_PRESENTATION_LETTERBOX);

    if (!SDL_InitSubSystem(SDL_INIT_AUDIO)) {
        printf("hello_sdl3: no audio: %s\n", SDL_GetError());
    } else {
        SDL_AudioSpec spec = {SDL_AUDIO_F32, 2, RATE};
        SDL_AudioStream *s = SDL_OpenAudioDeviceStream(SDL_AUDIO_DEVICE_DEFAULT_PLAYBACK, &spec, feed, NULL);
        if (s)
            SDL_ResumeAudioStreamDevice(s);
        else
            printf("hello_sdl3: no audio: %s\n", SDL_GetError());
    }

    for (long frame = 1;; frame++) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev))
            if (ev.type == SDL_EVENT_QUIT) {
                printf("hello_sdl3: quit frame=%ld\n", frame);
                SDL_Quit();
                return 0;
            }
        SDL_SetRenderDrawColor(r, 24, 16, 40, 255);
        SDL_RenderClear(r);
        SDL_FRect bar = {(float)(frame % W), H - 24, 8, 16};
        SDL_SetRenderDrawColor(r, 120, 200, 255, 255);
        SDL_RenderFillRect(r, &bar);
        SDL_RenderPresent(r);
        if (frame % 60 == 0)
            printf("hello_sdl3: alive frame=%ld\n", frame);
    }
}
