/* An SDL2 game that asks for a high-density window (SDL_WINDOW_ALLOW_HIGHDPI,
 * as many ports do for a Mac's screen), for the runner's Density test:
 * on its tenth frame it says the size of its window and the pixels it
 * draws ("density: window 1920x1080 pixels 1920x1080"), then draws until
 * it's told to quit. The console makes the window fullscreen. Built by "make -C console/runner density". */
#include <SDL2/SDL.h>
#include <stdio.h>

int main(int argc, char **argv)
{
    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        fprintf(stderr, "density: %s\n", SDL_GetError());
        return 2;
    }
    SDL_Window *win = SDL_CreateWindow("density", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED, 1280, 720,
                                       SDL_WINDOW_ALLOW_HIGHDPI);
    SDL_Renderer *r = win ? SDL_CreateRenderer(win, -1, 0) : NULL;
    if (!r) {
        fprintf(stderr, "density: %s\n", SDL_GetError());
        return 2;
    }
    for (int frame = 1;; frame++) {
        SDL_Event e;
        while (SDL_PollEvent(&e))
            if (e.type == SDL_QUIT) {
                SDL_DestroyRenderer(r);
                SDL_DestroyWindow(win);
                SDL_Quit();
                return 0;
            }
        SDL_SetRenderDrawColor(r, 32, 96, 160, 255);
        SDL_RenderClear(r);
        SDL_Rect square = {8, 8, 32, 32};
        SDL_SetRenderDrawColor(r, 255, 255, 255, 255);
        SDL_RenderFillRect(r, &square);  /* Exercise the GPU shader cache. */
        SDL_RenderPresent(r);
        if (frame == 10) {
            int ww, wh, pw, ph;
            SDL_GetWindowSize(win, &ww, &wh);
            SDL_GetRendererOutputSize(r, &pw, &ph);
            printf("density: window %dx%d pixels %dx%d\n", ww, wh, pw, ph);
            fflush(stdout);
        }
        SDL_Delay(16);
    }
}
