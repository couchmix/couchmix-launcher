/* A window made as GLFW makes one (Defold's, and many a port's), for the
 * runner's Toplevel test: libwayland-client dlopen()ed RTLD_LOCAL, its
 * calls taken by name from that handle, an xdg_toplevel with no app id
 * (or argv[1]'s, as a game that sets its own), one frame of shm, and an
 * exit 0 when the compositor closes it. Packed with its manifest by
 * "make -C spike/runner toplevel". It links libEGL only because the runner
 * refuses a program with no present library; it draws with shm. */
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
static uint32_t (*version_of)(struct wl_proxy *);
static const struct wl_interface *registry_if, *compositor_if, *surface_if, *shm_if, *pool_if, *buffer_if;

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

static struct wl_proxy *compositor, *shm, *wm_base;
static int configured, closed, width = 64, height = 64;

static void global(void *data, struct wl_proxy *registry, uint32_t name, const char *iface, uint32_t version)
{
    const struct wl_interface *want = !strcmp(iface, "wl_compositor") ? compositor_if
                                      : !strcmp(iface, "wl_shm")      ? shm_if
                                      : !strcmp(iface, "xdg_wm_base") ? &xdg_wm_base
                                                                      : NULL;
    if (!want)
        return;
    struct wl_proxy *p = marshal(registry, 0, want, 1, 0, name, want->name, 1, NULL); /* bind */
    if (want == compositor_if)
        compositor = p;
    else if (want == shm_if)
        shm = p;
    else
        wm_base = p;
}
static void global_remove(void *data, struct wl_proxy *registry, uint32_t name) {}
static const fn registry_listener[] = {(fn)global, (fn)global_remove};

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

    struct wl_proxy *surface = marshal(compositor, 0, surface_if, 1, 0, NULL);                /* create_surface */
    struct wl_proxy *xsurface = marshal(wm_base, 2, &xdg_surface, 1, 0, NULL, surface);       /* get_xdg_surface */
    add_listener(xsurface, surface_listener, NULL);
    struct wl_proxy *top = marshal(xsurface, 1, &xdg_toplevel, 1, 0, NULL);                   /* get_toplevel */
    add_listener(top, toplevel_listener, NULL);
    marshal(top, 2, NULL, 1, 0, "Toplevel");                                                  /* set_title */
    if (argc > 1)
        marshal(top, 3, NULL, 1, 0, argv[1]);                                                 /* set_app_id */
    marshal(surface, 6, NULL, 1, 0);                                                          /* commit */
    while (!configured && !closed)
        if (dispatch(display) < 0)
            return 3;

    int stride = width * 4, size = stride * height;
    int fd = memfd_create("toplevel", MFD_CLOEXEC);
    if (fd < 0 || ftruncate(fd, size) < 0)
        return 4;
    uint32_t *px = mmap(NULL, (size_t)size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (px == MAP_FAILED)
        return 4;
    for (int i = 0; i < width * height; i++)
        px[i] = 0xff2060a0;
    struct wl_proxy *pool = marshal(shm, 0, pool_if, 1, 0, NULL, fd, size);                   /* create_pool */
    struct wl_proxy *buffer = marshal(pool, 0, buffer_if, 1, 0, NULL, 0, width, height, stride, 1); /* XRGB8888 */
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
