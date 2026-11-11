/* benchcart: the bench's made-to-order cart (milestone 021). One program;
 * the bench writes a cart around it with the arguments a check needs
 * (couchmix_bench.bench_cart), as it once wrote wasm modules byte by byte.
 *
 *   --stall               never draws a frame (the launch deadline)
 *   --slow-start S        spins S seconds before its first frame (the
 *                         launcher's starting screen)
 *   --load-at S           S seconds after its first frame, a load: no
 *                         frames, and load progress on the heartbeat
 *                         ("A <load> <us> <done> <total>", 4 a second)
 *   --load-seconds S      the load takes S seconds (default 6)
 *   --load-bytes N        and is N bytes (default 600 MiB)
 *   --load-stall S        its bytes stop moving S seconds in (the same
 *                         line from then on): a hang
 *   --load-loop           instead, a new 1 MiB load every 250 ms for ever,
 *                         never a frame again (the load deadline)
 *   --frames N            exits after N frames (default: never)
 *
 * Logs "benchcart: ..." lines; quits on SDL_QUIT (SIGTERM). */
#define _GNU_SOURCE
#include <SDL2/SDL.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static double now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

static int hb = -1;

static void progress(unsigned load, unsigned long long done, unsigned long long total)
{
    if (hb < 0)
        return;
    char line[128];
    int n = snprintf(line, sizeof line, "A %u %llu %llu %llu\n", load, (unsigned long long)(now() * 1e6), done,
                     total);
    if (write(hb, line, (size_t)n) < 0)
        hb = -1;
}

static void sleep_s(double s)
{
    struct timespec ts = {(time_t)s, (long)((s - (double)(time_t)s) * 1e9)};
    nanosleep(&ts, NULL);
}

int main(int argc, char **argv)
{
    int stall = 0, loop = 0;
    double slow = 0, load_at = -1, load_s = 6, load_stall = -1;
    unsigned long long load_bytes = 600ull << 20;
    long frames_max = 0;
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i], *v = i + 1 < argc ? argv[i + 1] : "0";
        if (!strcmp(a, "--stall"))
            stall = 1;
        else if (!strcmp(a, "--load-loop"))
            loop = 1;
        else if (!strcmp(a, "--slow-start"))
            slow = atof(v), i++;
        else if (!strcmp(a, "--load-at"))
            load_at = atof(v), i++;
        else if (!strcmp(a, "--load-seconds"))
            load_s = atof(v), i++;
        else if (!strcmp(a, "--load-bytes"))
            load_bytes = strtoull(v, NULL, 10), i++;
        else if (!strcmp(a, "--load-stall"))
            load_stall = atof(v), i++;
        else if (!strcmp(a, "--frames"))
            frames_max = atol(v), i++;
    }
    const char *fd = getenv("COUCHMIX_HEARTBEAT_FD");
    hb = fd ? atoi(fd) : -1;
    setvbuf(stdout, NULL, _IOLBF, 0);
    printf("benchcart: init\n");
    if (stall) {
        printf("benchcart: stalling\n");
        for (;;)
            pause();
    }
    if (slow > 0) {
        printf("benchcart: starting slowly, %.1f s\n", slow);
        double until = now() + slow;
        volatile unsigned long spin = 0;
        while (now() < until)
            spin++;
    }
    if (SDL_Init(SDL_INIT_VIDEO) != 0) {
        printf("benchcart: no video: %s\n", SDL_GetError());
        return 3;
    }
    SDL_Window *w = SDL_CreateWindow("benchcart", SDL_WINDOWPOS_UNDEFINED, SDL_WINDOWPOS_UNDEFINED, 320, 180,
                                     SDL_WINDOW_RESIZABLE);
    SDL_Renderer *r = w ? SDL_CreateRenderer(w, -1, SDL_RENDERER_PRESENTVSYNC) : NULL;
    if (!r) {
        printf("benchcart: no renderer: %s\n", SDL_GetError());
        return 3;
    }
    double first = -1;
    int loaded = 0;
    unsigned load = 0;
    for (long frame = 1; !frames_max || frame <= frames_max; frame++) {
        SDL_Event ev;
        while (SDL_PollEvent(&ev))
            if (ev.type == SDL_QUIT) {
                printf("benchcart: quit at frame %ld\n", frame);
                return 0;
            }
        if (first >= 0 && load_at >= 0 && !loaded && now() - first >= load_at) {
            loaded = 1;
            if (loop) {
                printf("benchcart: loading for ever from frame %ld\n", frame);
                for (;;) {
                    progress(++load, 1 << 20, 1 << 20);
                    sleep_s(0.25);
                }
            }
            load++;
            printf("benchcart: load %u, %llu bytes over %.1f s, from frame %ld\n", load, load_bytes, load_s, frame);
            double t0 = now(), stop_at = load_stall >= 0 ? load_stall : 1e18;
            unsigned long long done = 0;
            while (now() - t0 < load_s) {
                double in = now() - t0;
                if (in < stop_at)
                    done = (unsigned long long)((double)load_bytes * (in / load_s));
                progress(load, done, load_bytes);
                sleep_s(0.25);
            }
            progress(load, load_bytes, load_bytes);
            printf("benchcart: load %u done\n", load);
        }
        SDL_SetRenderDrawColor(r, 20, 20, 30, 255);
        SDL_RenderClear(r);
        SDL_Rect bar = {(int)(frame % 320), 150, 8, 16};
        SDL_SetRenderDrawColor(r, 80, 220, 120, 255);
        SDL_RenderFillRect(r, &bar);
        SDL_RenderPresent(r);
        if (first < 0)
            first = now();
        if (frame % 60 == 0)
            printf("benchcart: alive frame=%ld\n", frame);
    }
    return 0;
}
