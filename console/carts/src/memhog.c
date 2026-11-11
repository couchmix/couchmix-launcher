/* memhog: allocates 16 MiB a frame and writes to every page, so it's
 * resident, and never frees any. Something outside the game (the scope's
 * MemoryMax, or the kernel's OOM killer) has to stop it.
 *
 * Lines:
 *   memhog: init
 *   memhog: N MiB              every 8 frames, what it holds
 *   memhog: grow failed at N MiB
 */
#include <SDL2/SDL.h>
#include <stdio.h>
#include <stdlib.h>

#define W 320
#define H 180
#define GROW (16u << 20)
#define PAGE 4096

/* The blocks, each pointing at the one before, so none is dead to the
 * compiler. */
static void *volatile held;

int main(void)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    printf("memhog: init\n");
    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        printf("memhog: no video: %s\n", SDL_GetError());
        return 3;
    }
    SDL_Window *win = SDL_CreateWindow("memhog", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED, W * 4, H * 4,
                                       SDL_WINDOW_RESIZABLE);
    SDL_Renderer *r = win ? SDL_CreateRenderer(win, -1, SDL_RENDERER_PRESENTVSYNC) : NULL;
    if (!r) {
        printf("memhog: no renderer: %s\n", SDL_GetError());
        return 3;
    }
    SDL_RenderSetLogicalSize(r, W, H);
    unsigned long mib = 0;
    for (long frame = 0;; frame++) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev))
            if (ev.type == SDL_QUIT)
                return 0;
        volatile char *block = malloc(GROW);
        if (!block) {
            printf("memhog: grow failed at %lu MiB\n", mib);
            SDL_SetRenderDrawColor(r, 200, 40, 40, 255);
            SDL_RenderClear(r);
            SDL_RenderPresent(r);
            continue;
        }
        for (size_t at = 0; at < GROW; at += PAGE)
            block[at] = 1;
        *(void *volatile *)block = held;
        held = (void *)block;
        mib += GROW >> 20;
        if (frame % 8 == 0)
            printf("memhog: %lu MiB\n", mib);
        unsigned long fill = mib * W / 4096;
        SDL_SetRenderDrawColor(r, 20, 20, 20, 255);
        SDL_RenderClear(r);
        SDL_Rect bar = {0, H / 2 - 10, (int)(fill < W ? fill : W), 20};
        SDL_SetRenderDrawColor(r, 220, 120, 40, 255);
        SDL_RenderFillRect(r, &bar);
        SDL_RenderPresent(r);
    }
}
