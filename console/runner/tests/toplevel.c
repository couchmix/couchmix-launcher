/* A window made as GLFW makes one (Defold's, and many a port's), for the
 * runner's Toplevel test: libwayland-client dlopen()ed RTLD_LOCAL, its
 * calls taken by name from that handle, an xdg_toplevel with no app id
 * (or argv[1]'s, as a game that sets its own), one frame of shm, and an
 * exit 0 when the compositor closes it. With --cursor instead, it's
 * fullscreen and sets a cursor of its own as the pointer enters, a 16x16
 * square of pure red, as GLFW sets libwayland-cursor's arrow ("toplevel:
 * cursor set"). With --fullscreen, it's fullscreen and says the output it
 * was told of, as GLFW reads it for its monitor ("toplevel: output 1920x1080
 * scale 1"), before the size it maps at. --fullscreen-dispatcher is the
 * same with the output's events taken as wayland-rs's system backend
 * (winit's, and so Bevy's) takes them: through a dispatcher
 * (wl_proxy_add_dispatcher), which wl_proxy_get_listener says the mark of.
 * Packed with its manifest by "make
 * -C console/runner toplevel". It links libEGL only because the runner refuses a program
 * with no present library; it draws with shm. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

struct wl_interface;
struct wl_message {
    const char *name, *signature;
    const struct wl_interface **types;
};
struct wl_interface {
    const char *name;
    int version, method_count;
    const struct wl_message *methods;
    int event_count;
    const struct wl_message *events;
};
struct wl_proxy;
typedef void (*fn)(void);

static struct wl_proxy *(*connect_display)(const char *);
static int (*roundtrip)(struct wl_proxy *);
static int (*dispatch)(struct wl_proxy *);
static struct wl_proxy *(*marshal)(struct wl_proxy *, uint32_t, const struct wl_interface *, uint32_t, uint32_t, ...);
static int (*add_listener)(struct wl_proxy *, const fn *, void *);
union wl_argument {
    int32_t i;
    uint32_t u;
    const char *s;
    void *o;
};
typedef int (*dispatcher_fn)(const void *, void *, uint32_t, const struct wl_message *, union wl_argument *);
static int (*add_dispatcher)(struct wl_proxy *, dispatcher_fn, const void *, void *);
static const void *(*get_listener)(struct wl_proxy *);
static uint32_t (*version_of)(struct wl_proxy *);
static const struct wl_interface *registry_if, *compositor_if, *surface_if, *shm_if, *pool_if, *buffer_if, *seat_if,
    *pointer_if, *output_if;

/* xdg-shell's, as wayland-scanner would make them; no request or event
 * of ours needs the types. */
static const struct wl_interface *no_types[8];
static const struct wl_message wm_base_requests[] = {
    {"destroy", "", no_types}, {"create_positioner", "n", no_types},
    {"get_xdg_surface", "no", no_types}, {"pong", "u", no_types},
};
static const struct wl_message wm_base_events[] = {{"ping", "u", no_types}};
static const struct wl_interface xdg_wm_base = {"xdg_wm_base", 1, 4, wm_base_requests, 1, wm_base_events};
static const struct wl_message surface_requests[] = {
    {"destroy", "", no_types}, {"get_toplevel", "n", no_types}, {"get_popup", "n?oo", no_types},
    {"set_window_geometry", "iiii", no_types}, {"ack_configure", "u", no_types},
};
static const struct wl_message surface_events[] = {{"configure", "u", no_types}};
static const struct wl_interface xdg_surface = {"xdg_surface", 1, 5, surface_requests, 1, surface_events};
static const struct wl_message toplevel_requests[] = {
    {"destroy", "", no_types}, {"set_parent", "?o", no_types}, {"set_title", "s", no_types},
    {"set_app_id", "s", no_types}, {"show_window_menu", "ouii", no_types}, {"move", "ou", no_types},
    {"resize", "ouu", no_types}, {"set_max_size", "ii", no_types}, {"set_min_size", "ii", no_types},
    {"set_maximized", "", no_types}, {"unset_maximized", "", no_types}, {"set_fullscreen", "?o", no_types},
    {"unset_fullscreen", "", no_types}, {"set_minimized", "", no_types},
};
static const struct wl_message toplevel_events[] = {{"configure", "iia", no_types}, {"close", "", no_types}};
static const struct wl_interface xdg_toplevel = {"xdg_toplevel", 1, 14, toplevel_requests, 2, toplevel_events};

static struct wl_proxy *compositor, *shm, *wm_base, *seat, *output;
static int configured, closed, width = 64, height = 64;
static int want_output; /* --fullscreen */
static struct wl_proxy *cursor_surface, *cursor_buffer;

static void global(void *data, struct wl_proxy *registry, uint32_t name, const char *iface, uint32_t version)
{
    const struct wl_interface *want = !strcmp(iface, "wl_compositor") ? compositor_if
                                      : !strcmp(iface, "wl_shm")      ? shm_if
                                      : !strcmp(iface, "xdg_wm_base") ? &xdg_wm_base
                                      : !strcmp(iface, "wl_seat")     ? seat_if
                                      : !strcmp(iface, "wl_output") && want_output && !output && version >= 2
                                          ? output_if
                                          : NULL;
    if (!want)
        return;
    uint32_t v = want == output_if ? 2 : 1; /* 2: its scale and done */
    struct wl_proxy *p = marshal(registry, 0, want, v, 0, name, want->name, v, NULL); /* bind */
    if (want == output_if)
        output = p;
    else if (want == compositor_if)
        compositor = p;
    else if (want == shm_if)
        shm = p;
    else if (want == seat_if)
        seat = p;
    else
        wm_base = p;
}
static void global_remove(void *data, struct wl_proxy *registry, uint32_t name) {}
static const fn registry_listener[] = {(fn)global, (fn)global_remove};

/* wl_output's version 2 events: its current mode and scale, said at its done. */
static int out_w, out_h, out_scale = 1, out_said;
static void output_geometry(void *data, struct wl_proxy *o, int32_t x, int32_t y, int32_t pw, int32_t ph,
                            int32_t subpixel, const char *make, const char *model, int32_t transform) {}
static void output_mode(void *data, struct wl_proxy *o, uint32_t flags, int32_t w, int32_t h, int32_t refresh)
{
    if (flags & 1) /* current */
        out_w = w, out_h = h;
}
static void output_done(void *data, struct wl_proxy *o)
{
    if (out_said++)
        return;
    printf("toplevel: output %dx%d scale %d\n", out_w, out_h, out_scale);
    fflush(stdout);
}
static void output_scale(void *data, struct wl_proxy *o, int32_t factor) { out_scale = factor; }
static const fn output_listener[] = {(fn)output_geometry, (fn)output_mode, (fn)output_done, (fn)output_scale};

/* The same events through a dispatcher, as an array each, with
 * wayland-rs's mark (its RUST_MANAGED) as the dispatcher's data. */
static const char rust_managed;
static int output_dispatcher(const void *mark, void *o, uint32_t opcode, const struct wl_message *msg,
                             union wl_argument *a)
{
    if (mark != &rust_managed)
        fprintf(stderr, "toplevel: a dispatcher given another's data\n");
    if (opcode == 1)
        output_mode(NULL, o, a[0].u, a[1].i, a[2].i, a[3].i);
    else if (opcode == 2)
        output_done(NULL, o);
    else if (opcode == 3)
        output_scale(NULL, o, a[0].i);
    return 0;
}

static void ping(void *data, struct wl_proxy *base, uint32_t serial) { marshal(base, 3, NULL, 1, 0, serial); }
static const fn wm_base_listener[] = {(fn)ping};

static void surface_configure(void *data, struct wl_proxy *xsurface, uint32_t serial)
{
    marshal(xsurface, 4, NULL, 1, 0, serial); /* ack_configure */
    configured = 1;
}
static const fn surface_listener[] = {(fn)surface_configure};

static void toplevel_configure(void *data, struct wl_proxy *top, int32_t w, int32_t h, void *states)
{
    if (!configured && w > 0 && h > 0)
        width = w, height = h;
}
static void toplevel_close(void *data, struct wl_proxy *top) { closed = 1; }
static const fn toplevel_listener[] = {(fn)toplevel_configure, (fn)toplevel_close};

/* wl_pointer's version 1 events: enter sets the cursor, as GLFW does. */
static void pointer_enter(void *data, struct wl_proxy *pointer, uint32_t serial, struct wl_proxy *surface, int32_t x,
                          int32_t y)
{
    marshal(pointer, 0, NULL, 1, 0, serial, cursor_surface, 0, 0); /* set_cursor */
    marshal(cursor_surface, 1, NULL, 1, 0, cursor_buffer, 0, 0);   /* attach */
    marshal(cursor_surface, 2, NULL, 1, 0, 0, 0, 16, 16);          /* damage */
    marshal(cursor_surface, 6, NULL, 1, 0);                        /* commit */
    printf("toplevel: cursor set\n");
    fflush(stdout);
}
static void pointer_leave(void *data, struct wl_proxy *pointer, uint32_t serial, struct wl_proxy *surface) {}
static void pointer_motion(void *data, struct wl_proxy *pointer, uint32_t time, int32_t x, int32_t y) {}
static void pointer_button(void *data, struct wl_proxy *pointer, uint32_t serial, uint32_t time, uint32_t button,
                           uint32_t state) {}
static void pointer_axis(void *data, struct wl_proxy *pointer, uint32_t time, uint32_t axis, int32_t value) {}
static const fn pointer_listener[] = {(fn)pointer_enter, (fn)pointer_leave, (fn)pointer_motion, (fn)pointer_button,
                                      (fn)pointer_axis};

/* A buffer of w x h pixels, all of one colour (XRGB8888). */
static struct wl_proxy *solid(int w, int h, uint32_t colour)
{
    int stride = w * 4, size = stride * h;
    int fd = memfd_create("toplevel", MFD_CLOEXEC);
    if (fd < 0 || ftruncate(fd, size) < 0)
        exit(4);
    uint32_t *px = mmap(NULL, (size_t)size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (px == MAP_FAILED)
        exit(4);
    for (int i = 0; i < w * h; i++)
        px[i] = colour;
    struct wl_proxy *pool = marshal(shm, 0, pool_if, 1, 0, NULL, fd, size);           /* create_pool */
    return marshal(pool, 0, buffer_if, 1, 0, NULL, 0, w, h, stride, 1);               /* create_buffer, XRGB8888 */
}

static void *need(void *lib, const char *name)
{
    void *p = dlsym(lib, name);
    if (!p) {
        fprintf(stderr, "toplevel: no %s\n", name);
        exit(2);
    }
    return p;
}

int main(int argc, char **argv)
{
    void *wl = dlopen("libwayland-client.so.0", RTLD_LAZY | RTLD_LOCAL);
    if (!wl) {
        fprintf(stderr, "toplevel: %s\n", dlerror());
        return 2;
    }
    connect_display = need(wl, "wl_display_connect");
    roundtrip = need(wl, "wl_display_roundtrip");
    dispatch = need(wl, "wl_display_dispatch");
    marshal = need(wl, "wl_proxy_marshal_flags");
    add_listener = need(wl, "wl_proxy_add_listener");
    version_of = need(wl, "wl_proxy_get_version");
    registry_if = need(wl, "wl_registry_interface");
    compositor_if = need(wl, "wl_compositor_interface");
    surface_if = need(wl, "wl_surface_interface");
    shm_if = need(wl, "wl_shm_interface");
    pool_if = need(wl, "wl_shm_pool_interface");
    buffer_if = need(wl, "wl_buffer_interface");
    seat_if = need(wl, "wl_seat_interface");
    pointer_if = need(wl, "wl_pointer_interface");
    output_if = need(wl, "wl_output_interface");
    add_dispatcher = need(wl, "wl_proxy_add_dispatcher");
    get_listener = need(wl, "wl_proxy_get_listener");
    int cursor = argc > 1 && !strcmp(argv[1], "--cursor");
    int by_dispatcher = argc > 1 && !strcmp(argv[1], "--fullscreen-dispatcher");
    want_output = by_dispatcher || (argc > 1 && !strcmp(argv[1], "--fullscreen"));

    struct wl_proxy *display = connect_display(NULL);
    if (!display) {
        fprintf(stderr, "toplevel: no Wayland display\n");
        return 2;
    }
    struct wl_proxy *registry = marshal(display, 1, registry_if, version_of(display), 0, NULL); /* get_registry */
    add_listener(registry, registry_listener, NULL);
    roundtrip(display);
    if (!compositor || !shm || !wm_base) {
        fprintf(stderr, "toplevel: the compositor lacks a global we need\n");
        return 2;
    }
    add_listener(wm_base, wm_base_listener, NULL);
    if (output && by_dispatcher) {
        add_dispatcher(output, output_dispatcher, &rust_managed, NULL);
        if (get_listener(output) != &rust_managed) {
            fprintf(stderr, "toplevel: wl_proxy_get_listener isn't the dispatcher's mark\n");
            return 5;
        }
    } else if (output) {
        add_listener(output, output_listener, NULL);
    }
    if (output)
        roundtrip(display); /* its events, said before the window maps */

    struct wl_proxy *surface = marshal(compositor, 0, surface_if, 1, 0, NULL);                /* create_surface */
    struct wl_proxy *xsurface = marshal(wm_base, 2, &xdg_surface, 1, 0, NULL, surface);       /* get_xdg_surface */
    add_listener(xsurface, surface_listener, NULL);
    struct wl_proxy *top = marshal(xsurface, 1, &xdg_toplevel, 1, 0, NULL);                   /* get_toplevel */
    add_listener(top, toplevel_listener, NULL);
    marshal(top, 2, NULL, 1, 0, "Toplevel");                                                  /* set_title */
    if (argc > 1 && !cursor && !want_output)
        marshal(top, 3, NULL, 1, 0, argv[1]);                                                 /* set_app_id */
    if (want_output)
        marshal(top, 11, NULL, 1, 0, NULL);                                                   /* set_fullscreen */
    if (cursor) {
        if (!seat) {
            fprintf(stderr, "toplevel: no seat\n");
            return 2;
        }
        marshal(top, 11, NULL, 1, 0, NULL);                                                   /* set_fullscreen */
        cursor_surface = marshal(compositor, 0, surface_if, 1, 0, NULL);
        cursor_buffer = solid(16, 16, 0x00ff0000);
        struct wl_proxy *pointer = marshal(seat, 0, pointer_if, 1, 0, NULL);                  /* get_pointer */
        add_listener(pointer, pointer_listener, NULL);
    }
    marshal(surface, 6, NULL, 1, 0);                                                          /* commit */
    while (!configured && !closed)
        if (dispatch(display) < 0)
            return 3;

    struct wl_proxy *buffer = solid(width, height, 0xff2060a0);
    marshal(surface, 1, NULL, 1, 0, buffer, 0, 0);                                            /* attach */
    marshal(surface, 2, NULL, 1, 0, 0, 0, width, height);                                     /* damage */
    marshal(surface, 6, NULL, 1, 0);                                                          /* commit */
    roundtrip(display);
    printf("toplevel: mapped %dx%d\n", width, height);
    fflush(stdout);

    while (!closed)
        if (dispatch(display) < 0)
            return 3;
    printf("toplevel: closed\n");
    return 0;
}
