/* Test export template, run by the real couchmix-godot as the stock one is.
 * A .pck cart: no --main-pack, and the pack beside the executable holds a
 * GDPC header and the test mode. A source .zip cart: --main-pack <zip>, and
 * the mode is the rest of the line after STUB_MARK in a stored entry (none:
 * the default, counting and saving every 30 frames). */
#define _GNU_SOURCE
#include <SDL2/SDL.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static long counter;

#define STUB_MARK "couchmix-stub-options:"
#define ZIP_READ_MAX (4 * 1024 * 1024)

/* The test mode in options (size bytes, NUL-terminated); 0, or -1 for a
 * pack that isn't there or isn't what it says. */
static int read_options(const char *path, int zip, char *options, size_t size)
{
    FILE *pack = fopen(path, "rb");
    if (!pack)
        return -1;
    if (!zip) {
        int ok = fseek(pack, 20, SEEK_SET) == 0;
        if (ok)
            fread(options, 1, size - 1, pack);
        fclose(pack);
        return ok ? 0 : -1;
    }
    char *buf = malloc(ZIP_READ_MAX + 1);
    if (!buf) {
        fclose(pack);
        return -1;
    }
    size_t n = fread(buf, 1, ZIP_READ_MAX, pack);
    fclose(pack);
    buf[n] = 0;
    if (n < 4 || memcmp(buf, "PK\x03\x04", 4)) {
        free(buf);
        return -1;
    }
    char *at = memmem(buf, n, STUB_MARK, strlen(STUB_MARK));
    if (at) {
        at += strlen(STUB_MARK);
        size_t len = strcspn(at, "\n");
        if (len >= size)
            len = size - 1;
        memcpy(options, at, len);
        options[len] = 0;
    }
    free(buf);
    return 0;
}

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
    /* couchmix-godot's two argvs: --display-driver wayland [--main-pack
     * <zip>] --fullscreen. */
    if (argc < 4 || strcmp(argv[1], "--display-driver") || strcmp(argv[2], "wayland"))
        return 2;
    const char *pack_path = "/run/couchmix/game/game.pck";
    int zip = 0;
    if (argc == 6 && !strcmp(argv[3], "--main-pack") && !strcmp(argv[5], "--fullscreen")) {
        pack_path = argv[4];
        zip = 1;
    } else if (argc != 4 || strcmp(argv[3], "--fullscreen"))
        return 2;
    char options[256] = {0};
    if (read_options(pack_path, zip, options, sizeof options) != 0) {
        printf("countcart: can't read the pack %s\n", pack_path);
        return 2;
    }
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
