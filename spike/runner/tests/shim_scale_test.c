/* The shim's COUCHMIX_HIDE_SCALE, against tests/native_stub.c: what the
 * game's listeners hear of a 4K TV at scale 2 is a 1920x1080 screen at
 * scale 1 (wl_output's scale and mode, the mode held until its done and
 * sent again when only the scale changes; wl_surface's preferred buffer
 * scale; wp_fractional_scale_v1's preferred scale), through a listener
 * linked or taken by name; wl_proxy_get_listener gives the game its own
 * table; a proxy gone takes the shim's table with it; anything else is
 * left alone. And the D line on the heartbeat: the size of the buffers
 * the game makes, when it changes. With "native" (COUCHMIX_HIDE_SCALE=0,
 * as for a cart with "native_scale": true), nothing is hidden.
 * make -C spike/runner test */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

struct wl_interface {
    const char *name;
    int version, method_count;
    const void *methods;
    int event_count;
    const void *events;
};
struct stub_proxy {
    const struct wl_interface *iface;
    uint32_t version;
    int id;
};

static const struct wl_interface wl_output = {"wl_output", 4, 0, NULL, 6, NULL};
static const struct wl_interface wl_surface = {"wl_surface", 6, 0, NULL, 4, NULL};
static const struct wl_interface fractional = {"wp_fractional_scale_v1", 1, 0, NULL, 1, NULL};
static const struct wl_interface wl_callback = {"wl_callback", 1, 0, NULL, 1, NULL};
/* The requests that make buffers, as a game's generated code has them. */
struct wl_message {
    const char *name, *signature;
    const void **types;
};
static const struct wl_message pool_requests[] = {{"create_buffer", "niiiiu", NULL}};
static const struct wl_interface wl_shm_pool = {"wl_shm_pool", 1, 1, pool_requests, 0, NULL};
static const struct wl_message params_requests[] = {
    {"destroy", "", NULL}, {"add", "huuuuu", NULL}, {"create", "iiuu", NULL}, {"create_immed", "niiuu", NULL},
};
static const struct wl_interface buffer_params = {"zwp_linux_buffer_params_v1", 4, 4, params_requests, 0, NULL};
static const struct wl_interface wl_buffer = {"wl_buffer", 1, 0, NULL, 0, NULL};
void *wl_proxy_marshal_flags(void *proxy, uint32_t opcode, const struct wl_interface *iface, uint32_t version,
                             uint32_t flags, ...);

int wl_proxy_add_listener(void *proxy, void (**impl)(void), void *data);
const void *wl_proxy_get_listener(void *proxy);
void wl_proxy_destroy(void *proxy);
void (**stub_listener(void *proxy, void **data))(void);

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: ", __LINE__); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

/* The game's listeners: what each heard, in order. */
static char heard[1024];
static void say(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void say(const char *fmt, ...)
{
    size_t n = strlen(heard);
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(heard + n, sizeof heard - n, fmt, ap);
    va_end(ap);
}

static void out_geometry(void *d, void *o, int32_t x, int32_t y, int32_t pw, int32_t ph, int32_t sub,
                         const char *make, const char *model, int32_t transform) { say("geometry "); }
static void out_mode(void *d, void *o, uint32_t flags, int32_t w, int32_t h, int32_t r)
{
    say("mode:%dx%d@%d/%u ", w, h, r, flags);
}
static void out_done(void *d, void *o) { say("done%s ", d == (void *)0x5eed ? "" : "(not our data)"); }
static void out_scale(void *d, void *o, int32_t f) { say("scale:%d ", f); }
static void out_name(void *d, void *o, const char *n) { say("name "); }
static void out_description(void *d, void *o, const char *n) { say("description "); }
static void (*output_listener[])(void) = {(void (*)(void))out_geometry, (void (*)(void))out_mode,
                                          (void (*)(void))out_done,     (void (*)(void))out_scale,
                                          (void (*)(void))out_name,     (void (*)(void))out_description};
static void out2_done(void *d, void *o) { say("done2 "); }
static void (*output_listener2[])(void) = {(void (*)(void))out_geometry, (void (*)(void))out_mode,
                                           (void (*)(void))out2_done,    (void (*)(void))out_scale,
                                           (void (*)(void))out_name,     (void (*)(void))out_description};

static void surf_enter(void *d, void *s, void *o) { say("enter "); }
static void surf_leave(void *d, void *s, void *o) { say("leave "); }
static void surf_scale(void *d, void *s, int32_t f) { say("buffer_scale:%d ", f); }
static void surf_transform(void *d, void *s, uint32_t t) { say("transform "); }
static void (*surface_listener[])(void) = {(void (*)(void))surf_enter, (void (*)(void))surf_leave,
                                           (void (*)(void))surf_scale, (void (*)(void))surf_transform};
static void frac_scale(void *d, void *f, uint32_t s) { say("fractional:%u ", s); }
static void (*fractional_listener[])(void) = {(void (*)(void))frac_scale};
static void callback_done(void *d, void *c, uint32_t t) { say("callback "); }
static void (*callback_listener[])(void) = {(void (*)(void))callback_done};

/* An event, as libwayland-client dispatches it: to the table it holds. */
static void (*slot(void *proxy, int i, void **data))(void)
{
    void (**t)(void) = stub_listener(proxy, data);
    return t ? t[i] : NULL;
}
static void geometry(void *o)
{
    void *d;
    ((void (*)(void *, void *, int32_t, int32_t, int32_t, int32_t, int32_t, const char *, const char *,
               int32_t))slot(o, 0, &d))(d, o, 0, 0, 1600, 900, 0, "Make", "Model", 0);
}
static void mode(void *o, int32_t w, int32_t h)
{
    void *d;
    ((void (*)(void *, void *, uint32_t, int32_t, int32_t, int32_t))slot(o, 1, &d))(d, o, 3, w, h, 60000);
}
static void done(void *o)
{
    void *d;
    ((void (*)(void *, void *))slot(o, 2, &d))(d, o);
}
static void scale(void *o, int32_t f)
{
    void *d;
    ((void (*)(void *, void *, int32_t))slot(o, 3, &d))(d, o, f);
}
static void names(void *o)
{
    void *d;
    ((void (*)(void *, void *, const char *))slot(o, 4, &d))(d, o, "HDMI-A-1");
    ((void (*)(void *, void *, const char *))slot(o, 5, &d))(d, o, "A TV");
}
/* What a 4K TV at scale 2 sends as a client binds its wl_output, in
 * wlroots' order. */
static void bound_4k(void *o)
{
    geometry(o);
    mode(o, 3840, 2160);
    scale(o, 2);
    names(o);
    done(o);
}

static int native_run(void)
{
    struct stub_proxy out = {&wl_output, 4, 1};
    wl_proxy_add_listener(&out, output_listener, (void *)0x5eed);
    void *d;
    CHECK(stub_listener(&out, &d) == output_listener, "the game's own table, not the shim's");
    bound_4k(&out);
    CHECK(!strcmp(heard, "geometry mode:3840x2160@60000/3 scale:2 name description done "), "heard: %s", heard);
    printf(fails ? "shim scale test (native): %d failed\n" : "shim scale test (native): ok\n", fails);
    return fails != 0;
}

int main(int argc, char **argv)
{
    int native = argc > 1 && !strcmp(argv[1], "native");
    if (!getenv("SCALE_TEST_SET")) {
        setenv("COUCHMIX_HIDE_SCALE", native ? "0" : "1", 1);
        setenv("SCALE_TEST_SET", "1", 1);
        int h[2];
        if (!native) { /* a heartbeat, for the D line */
            if (pipe(h))
                return 2;
            char v[16];
            snprintf(v, sizeof v, "%d", h[1]);
            setenv("COUCHMIX_HEARTBEAT_FD", v, 1);
            snprintf(v, sizeof v, "%d", h[0]);
            setenv("TEST_HB_READ", v, 1);
        }
        execv("/proc/self/exe", argv);
        return 2;
    }
    if (native)
        return native_run();

    /* The size the game draws at: its buffers', shm's or dmabuf's, said
     * once each time it changes; a cursor's left out. */
    struct stub_proxy pool = {&wl_shm_pool, 1, 7}, params = {&buffer_params, 4, 8};
    wl_proxy_marshal_flags(&pool, 0, &wl_buffer, 1, 0, NULL, 0, 1920, 1080, 7680, 1);
    wl_proxy_marshal_flags(&pool, 0, &wl_buffer, 1, 0, NULL, 0, 1920, 1080, 7680, 1);
    wl_proxy_marshal_flags(&pool, 0, &wl_buffer, 1, 0, NULL, 0, 24, 24, 96, 1);
    wl_proxy_marshal_flags(&params, 3, &wl_buffer, 4, 0, NULL, 1280, 720, 0x34325258u, 0u);
    wl_proxy_marshal_flags(&params, 2, NULL, 4, 0, 3840, 2160, 0x34325258u, 0u);
    char lines[256] = {0};
    usleep(20000);
    read(atoi(getenv("TEST_HB_READ")), lines, sizeof lines - 1);
    int w[3] = {0}, hh[3] = {0}, n = 0;
    for (char *l = strtok(lines, "\n"); l && n < 3; l = strtok(NULL, "\n"))
        if (sscanf(l, "D %d %d", &w[n], &hh[n]) == 2)
            n++;
    CHECK(n == 3 && w[0] == 1920 && hh[0] == 1080 && w[1] == 1280 && hh[1] == 720 && w[2] == 3840 && hh[2] == 2160,
          "D lines: %d: %dx%d %dx%d %dx%d", n, w[0], hh[0], w[1], hh[1], w[2], hh[2]);

    /* A 4K TV at scale 2: a 1920x1080 one at scale 1, the mode sent at the
     * done, after the scale it's divided by. */
    struct stub_proxy out = {&wl_output, 4, 1};
    CHECK(wl_proxy_add_listener(&out, output_listener, (void *)0x5eed) == 0, "listener added");
    void *d;
    CHECK(stub_listener(&out, &d) != output_listener, "libwayland-client calls the shim's table");
    CHECK(wl_proxy_get_listener(&out) == output_listener, "the game is given its own back");
    bound_4k(&out);
    CHECK(!strcmp(heard, "geometry scale:1 name description mode:1920x1080@60000/3 done "), "bound: %s", heard);

    /* The scale alone changes (the TV stays at 4K): the mode again, as it
     * now is. Then a mode alone, at scale 1 (another TV). */
    heard[0] = 0;
    scale(&out, 1);
    done(&out);
    CHECK(!strcmp(heard, "scale:1 mode:3840x2160@60000/3 done "), "scale 1: %s", heard);
    heard[0] = 0;
    mode(&out, 1280, 720);
    done(&out);
    CHECK(!strcmp(heard, "mode:1280x720@60000/3 done "), "720p: %s", heard);
    heard[0] = 0;
    mode(&out, 3840, 2160);
    scale(&out, 2);
    done(&out);
    CHECK(!strcmp(heard, "scale:1 mode:1920x1080@60000/3 done "), "4K again: %s", heard);
    heard[0] = 0;
    done(&out); /* nothing changed: no mode */
    CHECK(!strcmp(heard, "done "), "a done alone: %s", heard);

    /* A second listener on the same proxy is the game's error: refused,
     * and the first still hears, hidden. */
    CHECK(wl_proxy_add_listener(&out, output_listener2, NULL) == -1, "a second listener refused");
    heard[0] = 0;
    scale(&out, 1);
    done(&out);
    CHECK(!strcmp(heard, "scale:1 mode:3840x2160@60000/3 done "), "after a refused add: %s", heard);

    /* Gone, and its address taken again: the new listener's. */
    wl_proxy_destroy(&out);
    CHECK(wl_proxy_add_listener(&out, output_listener2, NULL) == 0, "a new proxy at the old address");
    heard[0] = 0;
    bound_4k(&out);
    CHECK(!strcmp(heard, "geometry scale:1 name description mode:1920x1080@60000/3 done2 "), "again: %s", heard);
    wl_proxy_destroy(&out);

    /* Taken by name from libwayland-client's handle, as GLFW and SDL take
     * them: the shim's. */
    void *lib = dlopen("libnative-stub.so", RTLD_NOW | RTLD_NOLOAD);
    CHECK(lib && dlsym(lib, "wl_proxy_add_listener") == (void *)wl_proxy_add_listener,
          "dlsym(handle) gives the shim's add_listener");
    CHECK(lib && dlsym(lib, "wl_proxy_get_listener") == (void *)wl_proxy_get_listener,
          "and its get_listener");

    /* A version 1 output has no scale and no done: left alone. */
    struct stub_proxy out1 = {&wl_output, 1, 2};
    wl_proxy_add_listener(&out1, output_listener, (void *)0x5eed);
    CHECK(stub_listener(&out1, &d) == output_listener, "a version 1 output: the game's table");

    /* A surface's preferred buffer scale (version 6), and a fractional
     * scale: 1. A version 5 surface has none: left alone. */
    struct stub_proxy surf = {&wl_surface, 6, 3}, surf5 = {&wl_surface, 5, 4}, frac = {&fractional, 1, 5};
    wl_proxy_add_listener(&surf, surface_listener, NULL);
    wl_proxy_add_listener(&surf5, surface_listener, NULL);
    wl_proxy_add_listener(&frac, fractional_listener, NULL);
    heard[0] = 0;
    ((void (*)(void *, void *, void *))slot(&surf, 0, &d))(d, &surf, NULL);
    ((void (*)(void *, void *, int32_t))slot(&surf, 2, &d))(d, &surf, 2);
    ((void (*)(void *, void *, uint32_t))slot(&surf, 3, &d))(d, &surf, 0);
    ((void (*)(void *, void *, uint32_t))slot(&frac, 0, &d))(d, &frac, 240);
    CHECK(!strcmp(heard, "enter buffer_scale:1 transform fractional:120 "), "surface: %s", heard);
    CHECK(stub_listener(&surf5, &d) == surface_listener, "a version 5 surface: the game's table");
    CHECK(wl_proxy_get_listener(&surf) == surface_listener && wl_proxy_get_listener(&frac) == fractional_listener,
          "their own tables back");

    /* Anything else: the game's own table. */
    struct stub_proxy cb = {&wl_callback, 1, 6};
    wl_proxy_add_listener(&cb, callback_listener, NULL);
    CHECK(stub_listener(&cb, &d) == callback_listener, "a callback: the game's table");

    printf(fails ? "shim scale test: %d failed\n" : "shim scale test: ok\n", fails);
    return fails != 0;
}
