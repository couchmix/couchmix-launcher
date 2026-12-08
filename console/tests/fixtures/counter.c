/* counter: SDL2 fixture for the real supervisor and power tests.
 * It counts its frames in its save, /save/counter, a decimal number: read
 * at the start, written every --save-every frames (default 30) and on quit,
 * each time to a temp file renamed over it. --crash-at N raises SIGSEGV on
 * frame N; --stall never draws; --frames N exits 0 after N frames.
 * Logs "counter:" lines. */
#define _GNU_SOURCE
#include <SDL2/SDL.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static long counter;

static void save(void)
{
    FILE *f = fopen("/save/counter.tmp", "w");
    if (!f) {
        printf("counter: can't save: %m\n");
        return;
    }
    fprintf(f, "%ld\n", counter);
    fflush(f);
    fsync(fileno(f));
    fclose(f);
    rename("/save/counter.tmp", "/save/counter");
}

int main(int argc, char **argv)
{
    long crash_at = 0, frames = 0, every = 30;
    int stall = 0;
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i], *v = i + 1 < argc ? argv[i + 1] : "0";
        if (!strcmp(a, "--stall"))
            stall = 1;
        else if (!strcmp(a, "--crash-at"))
            crash_at = atol(v), i++;
        else if (!strcmp(a, "--frames"))
            frames = atol(v), i++;
        else if (!strcmp(a, "--save-every"))
            every = atol(v), i++;
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    FILE *f = fopen("/save/counter", "r");
    if (f) {
        if (fscanf(f, "%ld", &counter) != 1)
            counter = 0;
        fclose(f);
    }
    printf("counter: from %ld\n", counter);
    if (stall) {
        printf("counter: stalling\n");
        for (;;)
            pause();
    }
    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        printf("counter: no video: %s\n", SDL_GetError());
        return 3;
    }
    SDL_Window *w = SDL_CreateWindow("counter", 0, 0, 160, 90, 0);
    SDL_Renderer *r = w ? SDL_CreateRenderer(w, -1, SDL_RENDERER_SOFTWARE) : NULL;
    if (!r) {
        printf("counter: no renderer: %s\n", SDL_GetError());
        return 3;
    }
    for (long frame = 1; !frames || frame <= frames; frame++) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev))
            if (ev.type == SDL_QUIT) {
                save();
                printf("counter: quit at %ld\n", counter);
                return 0;
            }
        counter++;
        SDL_SetRenderDrawColor(r, frame % 256, 40, 80, 255);
        SDL_RenderClear(r);
        SDL_RenderPresent(r);
        if (frame == crash_at) {
            printf("counter: crashing at frame %ld\n", frame);
            raise(SIGSEGV);
        }
        if (every > 0 && frame % every == 0)
            save();
        SDL_Delay(16);
    }
    save();
    return 0;
}
