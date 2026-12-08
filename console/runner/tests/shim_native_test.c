/* The shim for a game that isn't SDL's (GLFW's, as Defold's): its
 * windows' app id, through libwayland-client's request calls, linked or
 * taken by name; and its OpenAL faded and paused with the game, once
 * though two threads stop, asked outside the shim's own lock, left alone
 * when a context goes mid-fade, and let go silent for a quit, against
 * tests/native_stub.c.  make -C console/runner test */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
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

/* xdg-shell's requests, as a game's generated code has them. */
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

void *wl_proxy_marshal_flags(void *proxy, uint32_t opcode, const struct wl_interface *iface, uint32_t version,
                             uint32_t flags, ...);
void *wl_proxy_marshal_array_flags(void *proxy, uint32_t opcode, const struct wl_interface *iface, uint32_t version,
                                   uint32_t flags, union wl_argument *args);
void wl_proxy_destroy(void *proxy);
unsigned int eglSwapBuffers(void *dpy, void *surface);
void *alcCreateContext(void *dev, const int *attrs);
void alcDestroyContext(void *ctx);
char alcCloseDevice(void *dev);
char alcMakeContextCurrent(void *ctx);
void alListenerf(int param, float v);
void *stub_al_thread_ctx(void);
extern char stub_wl_log[4096];
extern float stub_al_gain[5], stub_al_gain_at_pause;
extern int stub_al_gain_sets, stub_al_pauses, stub_al_resumes, stub_al_stray_sets;
extern void *stub_al_paused[4], *stub_al_current, *stub_no_pause_device;
extern void (*stub_al_in_call)(void);
void stub_al_forget(void *ctx);

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: ", __LINE__); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

static int paused(void *dev)
{
    for (int i = 0; i < 4; i++)
        if (stub_al_paused[i] == dev)
            return 1;
    return 0;
}

/* Called from inside each OpenAL call the shim makes as it pauses: does a
 * call into the shim that takes its lock (as SDL's hooks do, which OpenAL
 * Soft's SDL2 backend calls holding OpenAL's lock) get through? */
static int probes, held;
static void *takes_dev_mu(void *arg)
{
    alcDestroyContext(NULL); /* no context: only the shim's bookkeeping */
    return NULL;
}
static void probe_dev_mu(void)
{
    pthread_t t;
    struct timespec until;
    probes++;
    pthread_create(&t, NULL, takes_dev_mu, NULL);
    clock_gettime(CLOCK_REALTIME, &until);
    until.tv_nsec += 200 * 1000000L;
    if (until.tv_nsec >= 1000000000L)
        until.tv_sec++, until.tv_nsec -= 1000000000L;
    if (pthread_timedjoin_np(t, NULL, &until)) {
        held++;
        pthread_detach(t); /* it gets the lock once the shim lets go */
    }
}

static void *swap(void *arg)
{
    eglSwapBuffers(NULL, NULL);
    return stub_al_thread_ctx(); /* the shim put the thread's context back */
}

static void send_ctl(int ctl, char cmd)
{
    CHECK(write(ctl, &cmd, 1) == 1, "write %c", cmd);
}

/* A quit while the game plays (Close game from a restart, a quit from the
 * dev tool): no pause to let go silent, so the Q fades its OpenAL out at
 * once, on the control thread, the device left playing, as the game closes;
 * nothing pauses it after. */
static int quit_playing(int ctl)
{
    void *dev = (void *)0x200;
    void *ctx = alcCreateContext(dev, NULL);
    void *odd = alcCreateContext(stub_no_pause_device, NULL);
    alcMakeContextCurrent(ctx);
    alListenerf(0x100A, 0.8f);
    eglSwapBuffers(NULL, NULL);
    usleep(20000);
    int sets = stub_al_gain_sets;
    send_ctl(ctl, 'Q');
    usleep(150000);
    CHECK(stub_al_gain[(intptr_t)ctx] == 0.0f && stub_al_gain_sets >= sets + 4, "faded out: %g, %d sets",
          stub_al_gain[(intptr_t)ctx], stub_al_gain_sets - sets);
    CHECK(stub_al_gain[(intptr_t)odd] == 0.0f, "a device that can't pause faded too: %g",
          stub_al_gain[(intptr_t)odd]);
    CHECK(stub_al_pauses == 0 && !paused(dev), "and nothing paused");
    CHECK(stub_al_current == ctx && stub_al_thread_ctx() == NULL, "the game's current context its own");
    send_ctl(ctl, 'S');
    usleep(50000);
    pthread_t t;
    void *left = (void *)1;
    pthread_create(&t, NULL, swap, NULL);
    pthread_join(t, &left);
    CHECK(stub_al_pauses == 0 && stub_al_gain[(intptr_t)ctx] == 0.0f, "quitting: never paused, still silent");
    printf(fails ? "shim native test (quit while playing): %d failed\n" : "shim native test (quit while playing): ok\n",
           fails);
    return fails != 0;
}

int main(int argc, char **argv)
{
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
        execv("/proc/self/exe", argv);
        return 2;
    }
    int ctl = atoi(getenv("TEST_CTL_WRITE"));
    if (argc > 1 && !strcmp(argv[1], "quit-playing"))
        return quit_playing(ctl);

    /* A toplevel gets the console's app id as it's made, and a game's own
     * set_app_id is sent with it; its other requests are its own. */
    struct stub_proxy surface = {&xdg_surface, 6, 1};
    struct stub_proxy *top = wl_proxy_marshal_flags(&surface, 1, &xdg_toplevel, 6, 0, NULL);
    CHECK(top && top->iface == &xdg_toplevel, "get_toplevel made a toplevel");
    wl_proxy_marshal_flags(top, 2, NULL, 6, 0, "My Game");
    wl_proxy_marshal_flags(top, 3, NULL, 6, 0, "my-game");
    CHECK(!strcmp(stub_wl_log, "1.get_toplevel() 10.set_app_id(couchmix-game) 10.set_title(My Game) "
                               "10.set_app_id(couchmix-game) "), "requests: %s", stub_wl_log);
    /* The same through the array call, and taken by name from the
     * library's handle (a game that dlopen()s libwayland-client). */
    void *lib = dlopen("libnative-stub.so", RTLD_NOW | RTLD_NOLOAD);
    CHECK(lib != NULL, "the stub's handle: %s", dlerror());
    void *(*by_name)(void *, uint32_t, const struct wl_interface *, uint32_t, uint32_t, union wl_argument *) =
        lib ? dlsym(lib, "wl_proxy_marshal_array_flags") : NULL;
    CHECK(by_name == wl_proxy_marshal_array_flags, "dlsym(handle) gives the shim's");
    stub_wl_log[0] = 0;
    union wl_argument none = {0}, theirs = {.s = "theirs"};
    struct stub_proxy *top2 = by_name ? by_name(&surface, 1, &xdg_toplevel, 6, 0, &none) : NULL;
    if (top2)
        by_name(top2, 3, NULL, 6, 0, &theirs);
    CHECK(!strcmp(stub_wl_log, "1.get_toplevel() 11.set_app_id(couchmix-game) 11.set_app_id(couchmix-game) "),
          "by name: %s", stub_wl_log);

    /* No cursor: a cursor surface (GLFW's way) is set as none; a cursor
     * shape (SDL's) goes as a cursor of none on its device's pointer, with
     * the game's serial; once the device or its pointer has gone, a shape
     * sends nothing (a pointer destroyed with no request, as
     * wl_pointer_destroy does, included). */
    stub_wl_log[0] = 0;
    struct stub_proxy pointer = {&wl_pointer, 9, 2}, cursor = {&wl_surface, 6, 3}, manager = {&shape_manager, 1, 4};
    wl_proxy_marshal_flags(&pointer, 0, NULL, 9, 0, 41u, &cursor, 5, 7);
    struct stub_proxy *device = wl_proxy_marshal_flags(&manager, 1, &shape_device, 1, 0, NULL, &pointer);
    wl_proxy_marshal_flags(device, 1, NULL, 1, 0, 42u, 1u);
    CHECK(!strcmp(stub_wl_log, "2.set_cursor(41,nil,0,0) 4.get_pointer(2) 2.set_cursor(42,nil,0,0) "),
          "cursor: %s", stub_wl_log);
    stub_wl_log[0] = 0;
    wl_proxy_marshal_flags(device, 0, NULL, 1, 1, NULL); /* destroy */
    struct stub_proxy *device2 = wl_proxy_marshal_flags(&manager, 1, &shape_device, 1, 0, NULL, &pointer);
    wl_proxy_destroy(&pointer);
    wl_proxy_marshal_flags(device2, 1, NULL, 1, 0, 43u, 1u);
    char want[128];
    snprintf(want, sizeof want, "%d.destroy() 4.get_pointer(2) 2.~ ", device->id);
    CHECK(!strcmp(stub_wl_log, want), "after they went: %s", stub_wl_log);

    /* OpenAL: a context on a device with ALC_SOFT_pause_device, its gain
     * the game's 0.8; one on a device without it. */
    void *dev = (void *)0x100;
    void *ctx = alcCreateContext(dev, NULL);
    void *odd = alcCreateContext(stub_no_pause_device, NULL);
    alcMakeContextCurrent(ctx);
    alListenerf(0x100A, 0.8f);
    eglSwapBuffers(NULL, NULL); /* the first frame starts the control thread */
    stub_al_in_call = probe_dev_mu;
    send_ctl(ctl, 'S');
    usleep(50000);
    pthread_t t;
    pthread_create(&t, NULL, swap, NULL);
    usleep(300000);
    stub_al_in_call = NULL;
    CHECK(probes > 0 && held == 0, "OpenAL called with the shim's lock held: %d of %d calls", held, probes);
    CHECK(paused(dev) && stub_al_gain[(intptr_t)ctx] == 0.0f, "faded out and paused: %d, gain %g", paused(dev),
          stub_al_gain[(intptr_t)ctx]);
    CHECK(stub_al_gain_sets >= 1 + 4, "the gain ramped: %d sets", stub_al_gain_sets);
    CHECK(stub_al_gain_at_pause == 0.0f, "silent before its device paused: %g", stub_al_gain_at_pause);
    CHECK(!paused(stub_no_pause_device) && stub_al_pauses == 1, "a device that can't pause is left alone");
    CHECK(stub_al_gain[(intptr_t)odd] == 1.0f, "and its gain");
    CHECK(stub_al_current == ctx, "the game's current context is its own");
    send_ctl(ctl, 'R');
    void *left = NULL;
    pthread_join(t, &left);
    CHECK(!paused(dev) && stub_al_resumes == 1, "resumed");
    CHECK(stub_al_gain[(intptr_t)ctx] == 0.8f, "at the game's gain: %g", stub_al_gain[(intptr_t)ctx]);
    CHECK(left == NULL, "the pausing thread's own context put back");

    /* Two threads stop in the pause (a present on each, or a present and
     * an SDL pump): faded out by the first and paused once, resumed once
     * both are let go, at the game's gain, not the faded one. */
    send_ctl(ctl, 'S');
    usleep(50000);
    pthread_t t2;
    pthread_create(&t, NULL, swap, NULL);
    usleep(150000); /* the first one's fade is done */
    pthread_create(&t2, NULL, swap, NULL);
    usleep(200000);
    CHECK(paused(dev) && stub_al_pauses == 2, "paused once: %d", stub_al_pauses);
    send_ctl(ctl, 'R');
    pthread_join(t, NULL);
    pthread_join(t2, NULL);
    CHECK(!paused(dev) && stub_al_resumes == 2, "resumed once: %d", stub_al_resumes);
    CHECK(stub_al_gain[(intptr_t)ctx] == 0.8f, "two threads, at the game's gain: %g", stub_al_gain[(intptr_t)ctx]);

    /* A context destroyed, a device closed: nothing to pause. */
    alcDestroyContext(ctx);
    alcCloseDevice(stub_no_pause_device);
    send_ctl(ctl, 'S');
    usleep(50000);
    pthread_create(&t, NULL, swap, NULL);
    usleep(200000);
    send_ctl(ctl, 'R');
    pthread_join(t, NULL);
    CHECK(stub_al_pauses == 2, "nothing paused after they went: %d", stub_al_pauses);

    /* A context destroyed on another thread as the pause fades it (here,
     * behind the shim's back, so it's still tracked): it can't be made the
     * pausing thread's, and its gain isn't set through none, which would
     * reach the game's current context. */
    void *gone = alcCreateContext(dev, NULL);
    stub_al_forget(gone);
    stub_al_stray_sets = 0;
    send_ctl(ctl, 'S');
    usleep(50000);
    pthread_create(&t, NULL, swap, NULL);
    usleep(300000);
    send_ctl(ctl, 'R');
    pthread_join(t, NULL);
    CHECK(stub_al_stray_sets == 0, "gain set with no context: %d times", stub_al_stray_sets);
    alcDestroyContext(gone);

    /* Let go for a quit (Q): the device resumed, so a game that waits for
     * its sound to drain can, but its gain left at 0, so nothing is heard
     * behind the Home menu as it saves. Last: a quit is for good. */
    void *ctx3 = alcCreateContext(dev, NULL);
    alcMakeContextCurrent(ctx3);
    alListenerf(0x100A, 0.8f);
    send_ctl(ctl, 'S');
    usleep(50000);
    pthread_create(&t, NULL, swap, NULL);
    usleep(300000);
    CHECK(paused(dev) && stub_al_gain[(intptr_t)ctx3] == 0.0f, "paused for the quit: %d %g", paused(dev),
          stub_al_gain[(intptr_t)ctx3]);
    send_ctl(ctl, 'Q');
    pthread_join(t, NULL);
    CHECK(!paused(dev) && stub_al_resumes == 4, "resumed for the quit: %d", stub_al_resumes);
    CHECK(stub_al_gain[(intptr_t)ctx3] == 0.0f, "and silent: %g", stub_al_gain[(intptr_t)ctx3]);

    printf(fails ? "shim native test: %d failed\n" : "shim native test: ok\n", fails);
    return fails != 0;
}
