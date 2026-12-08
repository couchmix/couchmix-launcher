/* A linked and an explicitly resolved Wayland client. */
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
extern char stub_wl_log[4096];
static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: ", __LINE__); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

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

    printf(fails ? "shim native test: %d failed\n" : "shim native test: ok\n", fails);
    return fails != 0;
}
