/* savecart: counts the frames it has presented in its save,
 * $HOME/savecart.sav, and carries on from the count it finds there. The
 * save is 8 bytes, little-endian: the magic 0x5A5EDA7A, then the count.
 * It's written as the first frame is presented, then once a second, and
 * as it quits (SDL_QUIT, which a SIGTERM is), each time whole to
 * savecart.sav.part and renamed over the last, so a kill never leaves half
 * a save. The native counterpart of wasmcart's savecart fixture.
 *
 *   --save-every S   seconds between writes while it plays (default 1);
 *                    0 writes only as it quits
 *
 * Lines:
 *   savecart: init, count=C      the count it carries on from
 *   savecart: quit frame=N count=C, saved
 */
#define _GNU_SOURCE
#include <SDL2/SDL.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define W 320
#define H 180
#define MAGIC 0x5A5EDA7Au

static char path[4096], part[4200];

static double now_s(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

static uint32_t load(void)
{
    unsigned char b[8];
    uint32_t count = 0;
    FILE *f = fopen(path, "rb");
    if (!f)
        return 0;
    if (fread(b, 1, 8, f) == 8 && (b[0] | b[1] << 8 | b[2] << 16 | (uint32_t)b[3] << 24) == MAGIC)
        count = b[4] | b[5] << 8 | b[6] << 16 | (uint32_t)b[7] << 24;
    fclose(f);
    return count;
}

static int save(uint32_t count)
{
    unsigned char b[8];
    uint32_t v[2] = {MAGIC, count};
    for (int i = 0; i < 8; i++)
        b[i] = (unsigned char)(v[i / 4] >> (8 * (i % 4)));
    FILE *f = fopen(part, "wb");
    if (!f)
        return 0;
    int ok = fwrite(b, 1, 8, f) == 8 && fflush(f) == 0 && fsync(fileno(f)) == 0;
    if (fclose(f) != 0 || !ok || rename(part, path) != 0) {
        unlink(part);
        return 0;
    }
    return 1;
}

int main(int argc, char **argv)
{
    double every = 1;
    for (int i = 1; i < argc; i++)
        if (!strcmp(argv[i], "--save-every") && i + 1 < argc)
            every = atof(argv[++i]);
    setvbuf(stdout, NULL, _IOLBF, 0);
    const char *home = getenv("HOME");
    snprintf(path, sizeof path, "%s/savecart.sav", home && *home ? home : ".");
    snprintf(part, sizeof part, "%s.part", path);
    uint32_t count = load();
    printf("savecart: init, count=%u\n", count);
    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        printf("savecart: no video: %s\n", SDL_GetError());
        return 3;
    }
    SDL_Window *win = SDL_CreateWindow("savecart", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED, W * 4, H * 4,
                                       SDL_WINDOW_RESIZABLE);
    SDL_Renderer *r = win ? SDL_CreateRenderer(win, -1, SDL_RENDERER_PRESENTVSYNC) : NULL;
    if (!r) {
        printf("savecart: no renderer: %s\n", SDL_GetError());
        return 3;
    }
    SDL_RenderSetLogicalSize(r, W, H);
    double next = 0;
    for (long frame = 1;; frame++) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev))
            if (ev.type == SDL_QUIT) {
                int ok = save(count);
                printf("savecart: quit frame=%ld count=%u, %s\n", frame, count, ok ? "saved" : "save failed");
                SDL_Quit();
                return 0;
            }
        SDL_SetRenderDrawColor(r, 20, 40, 36, 255);
        SDL_RenderClear(r);
        /* The count's low 16 bits, high bit first, lit for 1. */
        for (int b = 0; b < 16; b++) {
            int on = count >> (15 - b) & 1;
            SDL_Rect cell = {16 + b * 18, 60, 14, 20};
            SDL_SetRenderDrawColor(r, on ? 240 : 40, on ? 240 : 60, on ? 220 : 56, 255);
            SDL_RenderFillRect(r, &cell);
        }
        SDL_Rect bar = {(int)(frame % W), H - 24, 8, 16};
        SDL_SetRenderDrawColor(r, 80, 220, 120, 255);
        SDL_RenderFillRect(r, &bar);
        SDL_RenderPresent(r);
        count++;
        if (every > 0 && now_s() >= next) {
            save(count);
            next = now_s() + every;
        }
    }
}
