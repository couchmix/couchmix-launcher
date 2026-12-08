/* The shim for a game that dlopen()s what it links, RTLD_LOCAL, and takes
 * its calls by name from the handle: GLFW does so with libwayland-client,
 * and a cart might with its own OpenAL. Neither RTLD_NEXT nor the shim's
 * own lookups see such a library, so the shim finds it from the function
 * it was handed. tests/native_stub.c, loaded from argv[1] under
 * libwayland-client.so.0 and under argv[2], an OpenAL soname: the usual
 * libopenal.so.1, or libopenal.so.0, a cart's own, which the shim can't
 * find by name.  make -C console/runner test */
#include <dlfcn.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

struct wl_message {
    const char *name, *signature;
    const void **types;
};
struct wl_interface {
    const char *name;
    int version, method_count;
    const struct wl_message *methods;
    int event_count;
    const struct wl_message *events;
};
union wl_argument {
    int32_t i;
    uint32_t u;
    const char *s;
    void *o;
};
struct stub_proxy {
    const struct wl_interface *iface;
    uint32_t version;
    int id;
};

static const struct wl_message toplevel_requests[] = {
    {"destroy", "", NULL},   {"set_parent", "?o", NULL}, {"set_title", "s", NULL},
    {"set_app_id", "s", NULL}, {"show_window_menu", "ouii", NULL},
};
static const struct wl_interface xdg_toplevel = {"xdg_toplevel", 6, 5, toplevel_requests, 0, NULL};
static const struct wl_message surface_requests[] = {
    {"destroy", "", NULL}, {"get_toplevel", "n", NULL}, {"get_popup", "noo", NULL},
};
static const struct wl_interface xdg_surface = {"xdg_surface", 6, 3, surface_requests, 0, NULL};
/* The cursor's requests: wl_pointer's, and cursor-shape-v1's. */
static const struct wl_message pointer_requests[] = {{"set_cursor", "u?oii", NULL}, {"release", "", NULL}};
static const struct wl_interface wl_pointer = {"wl_pointer", 9, 2, pointer_requests, 0, NULL};
static const struct wl_message wl_surface_requests[] = {{"destroy", "", NULL}};
static const struct wl_interface wl_surface = {"wl_surface", 6, 1, wl_surface_requests, 0, NULL};
static const struct wl_message shape_device_requests[] = {{"destroy", "", NULL}, {"set_shape", "uu", NULL}};
static const struct wl_interface shape_device = {"wp_cursor_shape_device_v1", 1, 2, shape_device_requests, 0, NULL};
static const struct wl_message shape_manager_requests[] = {
    {"destroy", "", NULL}, {"get_pointer", "no", NULL}, {"get_tablet_tool_v2", "no", NULL},
};
static const struct wl_interface shape_manager = {"wp_cursor_shape_manager_v1", 1, 3, shape_manager_requests, 0,
                                                  NULL};

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: ", __LINE__); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

static void *need(void *lib, const char *name)
{
    void *p = lib ? dlsym(lib, name) : NULL;
    if (!p) {
        fprintf(stderr, "shim local test: no %s\n", name);
        exit(2);
    }
    return p;
}

static unsigned int (*swap_buffers)(void *, void *);
static void *swap(void *arg)
{
    swap_buffers(NULL, NULL);
    return NULL;
}

static void send_ctl(int ctl, char cmd)
{
    CHECK(write(ctl, &cmd, 1) == 1, "write %c", cmd);
}

int main(int argc, char **argv)
{
    if (argc != 3)
        return 2;
    if (!getenv("COUCHMIX_HEARTBEAT_FD")) {
        int h[2], c[2];
        if (pipe(h) || pipe(c))
            return 2;
        char v[16];
        snprintf(v, sizeof v, "%d", h[1]);
        setenv("COUCHMIX_HEARTBEAT_FD", v, 1);
        snprintf(v, sizeof v, "%d", c[0]);
        setenv("COUCHMIX_CONTROL_FD", v, 1);
        snprintf(v, sizeof v, "%d", c[1]);
        setenv("TEST_CTL_WRITE", v, 1);
        setenv("COUCHMIX_APP_ID", "couchmix-game", 1);
        setenv("COUCHMIX_HIDE_CURSOR", "1", 1);
        setenv("COUCHMIX_FULLSCREEN", "1", 1);
        execv("/proc/self/exe", argv);
        return 2;
    }
    int ctl = atoi(getenv("TEST_CTL_WRITE"));
    /* Mutate and unset COUCHMIX_APP_ID after shim_init() to verify strdup()
     * prevents UAF and app_id spoofing on subsequent Wayland toplevels. */
    setenv("COUCHMIX_APP_ID", "spoofed-game-id", 1);
    unsetenv("COUCHMIX_APP_ID");
    char path[512];
    snprintf(path, sizeof path, "%s/libwayland-client.so.0", argv[1]);
    void *wl = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    CHECK(wl != NULL, "%s: %s", path, dlerror());
    snprintf(path, sizeof path, "%s/%s", argv[1], argv[2]);
    void *al = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    CHECK(al != NULL, "%s: %s", path, dlerror());
    if (!wl || !al)
        return 1;

    /* Wayland, as GLFW calls it: the protocol's inline functions call
     * wl_proxy_marshal_flags, taken by name, which reaches the shim
     * through the library's PLT. The shim finds the library's own array
     * call and wl_proxy_get_class with no RTLD_NEXT to find them by. */
    void *(*marshal_flags)(void *, uint32_t, const struct wl_interface *, uint32_t, uint32_t, ...) =
        need(wl, "wl_proxy_marshal_flags");
    char *log = need(wl, "stub_wl_log");
    struct stub_proxy surface = {&xdg_surface, 6, 1};
    struct stub_proxy *top = marshal_flags(&surface, 1, &xdg_toplevel, 6, 0, NULL);
    CHECK(top && top->iface == &xdg_toplevel, "get_toplevel made a toplevel");
    if (top)
        marshal_flags(top, 3, NULL, 6, 0, "my-game");
    CHECK(!strcmp(log, "1.get_toplevel() 10.set_app_id(couchmix-game) 10.set_app_id(couchmix-game) "),
          "requests: %s", log);
    /* No cursor, as GLFW sets one (a surface) and as SDL does (a shape),
     * and wl_proxy_destroy taken by name passes on to the library's. */
    log[0] = 0;
    void (*proxy_destroy)(void *) = need(wl, "wl_proxy_destroy");
    struct stub_proxy pointer = {&wl_pointer, 9, 2}, cursor = {&wl_surface, 6, 3}, manager = {&shape_manager, 1, 4};
    marshal_flags(&pointer, 0, NULL, 9, 0, 41u, &cursor, 5, 7);
    struct stub_proxy *device = marshal_flags(&manager, 1, &shape_device, 1, 0, NULL, &pointer);
    if (device)
        marshal_flags(device, 1, NULL, 1, 0, 42u, 1u);
    proxy_destroy(&pointer);
    if (device)
        marshal_flags(device, 1, NULL, 1, 0, 43u, 1u);
    CHECK(!strcmp(log, "2.set_cursor(41,nil,0,0) 4.get_pointer(2) 2.set_cursor(42,nil,0,0) 2.~ "), "cursor: %s",
          log);

    /* OpenAL: contexts made through the handle's alcCreateContext (the
     * shim's, passing on to the stub's) are faded and paused with the game,
     * by the functions of that same library, and resumed at their gain. */
    void *(*create)(void *, const int *) = need(al, "alcCreateContext");
    char (*make_current)(void *) = need(al, "alcMakeContextCurrent");
    void (*listenerf)(int, float) = need(al, "alListenerf");
    float *gain = need(al, "stub_al_gain"), *at_pause = need(al, "stub_al_gain_at_pause");
    int *pauses = need(al, "stub_al_pauses"), *resumes = need(al, "stub_al_resumes");
    swap_buffers = need(wl, "eglSwapBuffers"); /* the shim's, as GLFW takes it */
    void *ctx = create((void *)0x100, NULL);
    make_current(ctx);
    listenerf(0x100A, 0.8f);
    swap_buffers(NULL, NULL); /* the first frame starts the control thread */
    send_ctl(ctl, 'S');
    usleep(50000);
    pthread_t t;
    pthread_create(&t, NULL, swap, NULL);
    usleep(300000);
    CHECK(*pauses == 1 && gain[(intptr_t)ctx] == 0.0f, "faded out and paused: %d, gain %g", *pauses,
          gain[(intptr_t)ctx]);
    CHECK(*at_pause == 0.0f, "silent before its device paused: %g", *at_pause);
    send_ctl(ctl, 'R');
    pthread_join(t, NULL);
    CHECK(*resumes == 1 && gain[(intptr_t)ctx] == 0.8f, "resumed at the game's gain: %d, %g", *resumes,
          gain[(intptr_t)ctx]);

    /* SDL2 and SDL3 loaded RTLD_LOCAL (Defold, PySDL2, MonoGame): dlsym()
     * stores per-hook *_next pointers atomically so none of the 10 SDL
     * hooks abort on RTLD_NEXT, and SDL_WaitEvent resolves
     * SDL_WaitEventTimeout beside SDL_WaitEvent_next even when
     * SDL_WaitEventTimeout was never dlsym()ed directly. */
    if (!strcmp(argv[2], "libopenal.so.1")) {
        snprintf(path, sizeof path, "%s/libSDL2-2.0.so.0", argv[1]);
        void *sdl2 = dlopen(path, RTLD_NOW | RTLD_LOCAL);
        CHECK(sdl2 != NULL, "%s: %s", path, dlerror());
        if (sdl2) {
            void *(*create_win)(const char *, int, int, int, int, uint32_t) = need(sdl2, "SDL_CreateWindow");
            uint32_t (*open_dev)(const char *, int, const void *, void *, int) = need(sdl2, "SDL_OpenAudioDevice");
            void (*close_dev)(uint32_t) = need(sdl2, "SDL_CloseAudioDevice");
            int (*open_aud)(void *, void *) = need(sdl2, "SDL_OpenAudio");
            void (*close_aud)(void) = need(sdl2, "SDL_CloseAudio");
            int (*poll_ev)(void *) = need(sdl2, "SDL_PollEvent");
            void (*pump_ev)(void) = need(sdl2, "SDL_PumpEvents");
            int (*wait_ev)(void *) = need(sdl2, "SDL_WaitEvent");
            uint32_t *win_flags = need(sdl2, "stub_window_flags");
            int *pumps_cnt = need(sdl2, "stub_pumps");
            int *open_cnt = need(sdl2, "stub_open_audio_calls");
            int *close_cnt = need(sdl2, "stub_close_audio_calls");
            int *close_dev_cnt = need(sdl2, "stub_close_device_calls");
            int *events = need(sdl2, "stub_events");
            int *fail_imm = need(sdl2, "stub_wait_fail_immediate");

            create_win("t", 0, 0, 640, 480, 0x2);
            CHECK(*win_flags == (0x2 | 0x1001), "RTLD_LOCAL SDL2 fullscreen flags: %#x", *win_flags);
            uint32_t dev_id = open_dev(NULL, 0, NULL, NULL, 0);
            CHECK(dev_id == 2, "RTLD_LOCAL SDL_OpenAudioDevice: %u", dev_id);
            close_dev(dev_id);
            CHECK(*close_dev_cnt == 1, "RTLD_LOCAL SDL_CloseAudioDevice: %d", *close_dev_cnt);
            CHECK(open_aud(NULL, NULL) == -1 && *open_cnt == 1, "RTLD_LOCAL SDL_OpenAudio: %d", *open_cnt);
            close_aud();
            CHECK(*close_cnt == 1, "RTLD_LOCAL SDL_CloseAudio: %d", *close_cnt);
            CHECK(poll_ev(NULL) == 0, "RTLD_LOCAL SDL_PollEvent");
            int before_pumps = *pumps_cnt;
            pump_ev();
            CHECK(*pumps_cnt == before_pumps + 1, "RTLD_LOCAL SDL_PumpEvents: %d", *pumps_cnt);
            /* Call SDL_WaitEvent BEFORE dlsym(sdl2, "SDL_WaitEventTimeout")! */
            __atomic_store_n(events, 1, __ATOMIC_SEQ_CST);
            CHECK(wait_ev(NULL) == 1, "RTLD_LOCAL SDL_WaitEvent without prior SDL_WaitEventTimeout dlsym");
            *fail_imm = 1;
            CHECK(wait_ev(NULL) == 0, "RTLD_LOCAL SDL_WaitEvent immediate error returns 0");
            *fail_imm = 0;
            int (*wait_to)(void *, int) = need(sdl2, "SDL_WaitEventTimeout");
            CHECK(wait_to(NULL, 20) == 0, "RTLD_LOCAL SDL_WaitEventTimeout timeout");
        }
    } else {
        snprintf(path, sizeof path, "%s/libSDL3.so.0", argv[1]);
        void *sdl3 = dlopen(path, RTLD_NOW | RTLD_LOCAL);
        CHECK(sdl3 != NULL, "%s: %s", path, dlerror());
        if (sdl3) {
            void *(*create_win)(const char *, int, int, uint64_t) = need(sdl3, "SDL_CreateWindow");
            uint32_t (*open_dev)(uint32_t, const void *) = need(sdl3, "SDL_OpenAudioDevice");
            void *(*open_stream)(uint32_t, const void *, void *, void *) = need(sdl3, "SDL_OpenAudioDeviceStream");
            void (*close_dev)(uint32_t) = need(sdl3, "SDL_CloseAudioDevice");
            _Bool (*poll_ev)(void *) = need(sdl3, "SDL_PollEvent");
            void (*pump_ev)(void) = need(sdl3, "SDL_PumpEvents");
            _Bool (*wait_ev)(void *) = need(sdl3, "SDL_WaitEvent");
            uint64_t *win_flags = need(sdl3, "stub3_window_flags");
            int *closed_cnt = need(sdl3, "stub3_closed_devices");
            int *pumps_cnt = need(sdl3, "stub3_pumps");
            int *events = need(sdl3, "stub3_events");
            int *wait_fail = need(sdl3, "stub3_wait_fail");

            create_win("t", 640, 480, 0x20);
            CHECK(*win_flags == (0x20 | 0x1), "RTLD_LOCAL SDL3 fullscreen flags: %#llx",
                  (unsigned long long)*win_flags);
            CHECK(open_dev(0, NULL) == 3, "RTLD_LOCAL SDL3 SDL_OpenAudioDevice");
            CHECK(open_stream(0, NULL, NULL, NULL) == (void *)4, "RTLD_LOCAL SDL3 SDL_OpenAudioDeviceStream");
            close_dev(3);
            CHECK(*closed_cnt == 1, "RTLD_LOCAL SDL3 SDL_CloseAudioDevice: %d", *closed_cnt);
            *events = 1;
            CHECK(poll_ev(NULL) == 1 && poll_ev(NULL) == 0, "RTLD_LOCAL SDL3 SDL_PollEvent");
            pump_ev();
            CHECK(*pumps_cnt >= 1, "RTLD_LOCAL SDL3 SDL_PumpEvents: %d", *pumps_cnt);
            *events = 1;
            CHECK(wait_ev(NULL) == 1, "RTLD_LOCAL SDL3 SDL_WaitEvent");
            *wait_fail = 1;
            CHECK(wait_ev(NULL) == 0, "RTLD_LOCAL SDL3 SDL_WaitEvent immediate error");
            *wait_fail = 0;
            _Bool (*wait_to)(void *, int32_t) = need(sdl3, "SDL_WaitEventTimeout");
            CHECK(wait_to(NULL, 20) == 0, "RTLD_LOCAL SDL3 SDL_WaitEventTimeout");
        }
    }

    printf(fails ? "shim local test (%s): %d failed\n" : "shim local test (%s): ok\n", argv[2], fails);
    return fails != 0;
}
