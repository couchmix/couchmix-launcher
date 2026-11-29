/* Test export template. The fixture pack contains a GDPC header and test mode. */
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
        printf("countcart: can't save: %m\n");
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
    if (argc != 4 || strcmp(argv[1], "--display-driver") || strcmp(argv[2], "wayland")
            || strcmp(argv[3], "--fullscreen"))
        return 2;
    FILE *pack = fopen("/run/couchmix/game/game.pck", "rb");
    if (!pack)
        return 2;
    char options[256] = {0};
    if (fseek(pack, 20, SEEK_SET) != 0) {
        fclose(pack);
        return 2;
    }
    fread(options, 1, sizeof options - 1, pack);
    fclose(pack);
    long crash_at = 0, frames = 0, every = 30;
    int stall = 0, memhog = 0;
    for (char *word = strtok(options, " "); word; word = strtok(NULL, " ")) {
        if (!strcmp(word, "--stall") || !strcmp(word, "hang"))
            stall = 1;
        else if (!strcmp(word, "crash"))
            crash_at = 10;
        else if (!strcmp(word, "memhog"))
            memhog = 1;
        else if (!strcmp(word, "probe") || !strcmp(word, "savecart"))
            continue;
        else {
            char *value = strtok(NULL, " ");
            if (!value)
                return 2;
            if (!strcmp(word, "--crash-at"))
                crash_at = atol(value);
            else if (!strcmp(word, "--frames"))
                frames = atol(value);
            else if (!strcmp(word, "--save-every"))
                every = atol(value);
            else
                return 2;
        }
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    FILE *f = fopen("/save/counter", "r");
    if (f) {
        if (fscanf(f, "%ld", &counter) != 1)
            counter = 0;
        fclose(f);
    }
    printf("countcart: from %ld\n", counter);
    if (stall) {
        printf("countcart: stalling\n");
        for (;;)
            pause();
    }
    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        printf("countcart: no video: %s\n", SDL_GetError());
        return 3;
    }
    SDL_Window *w = SDL_CreateWindow("countcart", 0, 0, 160, 90, 0);
    SDL_Renderer *r = w ? SDL_CreateRenderer(w, -1, SDL_RENDERER_SOFTWARE) : NULL;
    if (!r) {
        printf("countcart: no renderer: %s\n", SDL_GetError());
        return 3;
    }
    for (long frame = 1; !frames || frame <= frames; frame++) {
        if (memhog) {
            volatile char *pages = malloc(16 * 1024 * 1024);
            if (!pages)
                return 1;
            for (int i = 0; i < 16 * 1024 * 1024; i += 4096)
                pages[i] = 1;
        }
        SDL_Event ev;
        while (SDL_PollEvent(&ev))
            if (ev.type == SDL_QUIT) {
                save();
                printf("countcart: quit at %ld\n", counter);
                return 0;
            }
        counter++;
        SDL_SetRenderDrawColor(r, frame % 256, 40, 80, 255);
        SDL_RenderClear(r);
        SDL_RenderPresent(r);
        if (frame == crash_at) {
            printf("countcart: crashing at frame %ld\n", frame);
            raise(SIGSEGV);
        }
        if (every > 0 && frame % every == 0)
            save();
        SDL_Delay(16);
    }
    save();
    return 0;
}
