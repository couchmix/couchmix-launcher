/* Test export template, run by the real couchmix-godot as the stock one is.
 * Like the stock template it loads only game.pck beside its executable and
 * refuses --main-pack. A test .pck cart (pack format 3) holds a GDPC header
 * and the test mode at byte 20. A source .zip cart reaches it as the pack
 * the jail made from it (runner/godot_pck.py, format 4), with the mode the
 * rest of the line after STUB_MARK in one of its files (none: the default,
 * counting and saving every 30 frames). */
#define _GNU_SOURCE
#include <SDL2/SDL.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static long counter;

#define STUB_MARK "couchmix-stub-options:"
#define PACK_READ_MAX (4 * 1024 * 1024)

/* The test mode in options (size bytes, NUL-terminated); 0, or -1 for a
 * pack that isn't there or isn't what it says. */
static int read_options(const char *path, char *options, size_t size)
{
    FILE *pack = fopen(path, "rb");
    if (!pack)
        return -1;
    char *buf = malloc(PACK_READ_MAX + 1);
    if (!buf) {
        fclose(pack);
        return -1;
    }
    size_t n = fread(buf, 1, PACK_READ_MAX, pack);
    fclose(pack);
    buf[n] = 0;
    if (n < 8 || memcmp(buf, "GDPC", 4)) {
        free(buf);
        return -1;
    }
    uint32_t format;
    memcpy(&format, buf + 4, sizeof format);
    if (format == 3) {
        if (n > 20) {
            size_t len = n - 20 < size - 1 ? n - 20 : size - 1;
            memcpy(options, buf + 20, len);
            options[len] = 0;
        }
        free(buf);
        return 0;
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
    /* couchmix-godot's argv: --display-driver wayland
     * --rendering-method M --rendering-driver D --fullscreen, with M/D one
     * of its renderer presets. */
    static const char *const renderers[][2] = {
        {"gl_compatibility", "opengl3_es"}, {"mobile", "vulkan"}, {"forward_plus", "vulkan"},
    };
    if (argc < 8 || strcmp(argv[1], "--display-driver") || strcmp(argv[2], "wayland") ||
        strcmp(argv[3], "--rendering-method") || strcmp(argv[5], "--rendering-driver"))
        return 2;
    int known = 0;
    for (size_t i = 0; i < sizeof renderers / sizeof renderers[0]; i++)
        if (!strcmp(argv[4], renderers[i][0]) && !strcmp(argv[6], renderers[i][1]))
            known = 1;
    if (!known)
        return 2;
    const char *pack_path = "/run/couchmix/game/game.pck";
    if (argc != 8 || strcmp(argv[7], "--fullscreen"))
        return 2;
    char options[256] = {0};
    if (read_options(pack_path, options, sizeof options) != 0) {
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
    printf("countcart: renderer %s/%s\n", argv[4], argv[6]);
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
