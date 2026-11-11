/* hang: renders normally for 15 seconds or 900 frames, whichever comes
 * first (so headless runs hang too), past the supervisor's 10 s warm-up
 * grace after the first frame, then spins forever on its main thread
 * without presenting. The heartbeat stops while the process keeps burning
 * a core, and a SIGTERM then does nothing: SDL queues the quit, and
 * nothing reads it.
 *
 * Lines:
 *   hang: init, will hang after 15s
 *   hang: hanging now
 *   hang: quit frame=N           (a quit before it hangs)
 */
#include <SDL2/SDL.h>
#include <stdio.h>
#include <time.h>

#define W 320
#define H 180
#define HANG_AFTER_MS 15000.0
#define HANG_AFTER_FRAMES 900

static double now_ms(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec * 1e3 + (double)ts.tv_nsec / 1e6;
}

int main(void)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    printf("hang: init, will hang after 15s\n");
    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        printf("hang: no video: %s\n", SDL_GetError());
        return 3;
    }
    SDL_Window *win = SDL_CreateWindow("hang", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED, W * 4, H * 4,
                                       SDL_WINDOW_RESIZABLE);
    SDL_Renderer *r = win ? SDL_CreateRenderer(win, -1, SDL_RENDERER_PRESENTVSYNC) : NULL;
    if (!r) {
        printf("hang: no renderer: %s\n", SDL_GetError());
        return 3;
    }
    double start = now_ms();
    /* frames: how many it has presented. */
    for (long frames = 0;; frames++) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev))
            if (ev.type == SDL_QUIT) {
                printf("hang: quit frame=%ld\n", frames + 1);
                return 0;
            }
        if (now_ms() - start >= HANG_AFTER_MS || frames >= HANG_AFTER_FRAMES) {
            printf("hang: hanging now\n");
            volatile unsigned spin = 0; /* volatile, so the loop stays */
            for (;;)
                spin++;
        }
        SDL_SetRenderDrawColor(r, (Uint8)(frames * 2), 40, 40, 255);
        SDL_RenderClear(r);
        SDL_RenderPresent(r);
    }
}
