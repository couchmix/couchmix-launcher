/* crash: dies of SIGSEGV on frame 10, after presenting 9, which is the
 * fastest way to exercise repeated-failure detection. A real fault: a
 * store through a pointer the compiler can't see is null. No core file.
 *
 * Lines:
 *   crash: init, will segfault on frame 10
 */
#include <SDL2/SDL.h>
#include <stdio.h>
#include <sys/resource.h>

#define CRASH_AT 10

int *volatile nowhere; /* null, as far as the compiler knows only at run time */

int main(void)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    printf("crash: init, will segfault on frame %d\n", CRASH_AT);
    struct rlimit none = {0, 0};
    setrlimit(RLIMIT_CORE, &none);
    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        printf("crash: no video: %s\n", SDL_GetError());
        return 3;
    }
    SDL_Window *win = SDL_CreateWindow("crash", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED, 1280, 720,
                                       SDL_WINDOW_RESIZABLE);
    SDL_Renderer *r = win ? SDL_CreateRenderer(win, -1, SDL_RENDERER_PRESENTVSYNC) : NULL;
    if (!r) {
        printf("crash: no renderer: %s\n", SDL_GetError());
        return 3;
    }
    for (int frame = 1;; frame++) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev))
            if (ev.type == SDL_QUIT)
                return 0;
        if (frame >= CRASH_AT)
            *nowhere = frame;
        SDL_SetRenderDrawColor(r, 40, 40, 120, 255);
        SDL_RenderClear(r);
        SDL_RenderPresent(r);
    }
}
