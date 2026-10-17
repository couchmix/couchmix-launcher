/* A stand-in for what a game that isn't SDL's links, for the shim's
 * native test: eglSwapBuffers; libwayland-client's request calls (its
 * wl_proxy_marshal_flags reaches wl_proxy_marshal_array_flags through the
 * PLT, as the real one does, so the shim sees both). It records what
 * reached it. */
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int stub_swaps;
unsigned int eglSwapBuffers(void *dpy, void *surface)
{
    stub_swaps++;
    return 1;
}

/* ── Wayland ── */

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

char stub_wl_log[4096]; /* "<id>.<request>(<string>) " for each request */
static int next_id = 10;

void *wl_proxy_marshal_array_flags(void *proxy, uint32_t opcode, const struct wl_interface *iface, uint32_t version,
                                   uint32_t flags, union wl_argument *args)
{
    struct stub_proxy *p = proxy;
    const struct wl_message *m = &p->iface->methods[opcode];
    size_t n = strlen(stub_wl_log);
    snprintf(stub_wl_log + n, sizeof stub_wl_log - n, "%d.%s(%s) ", p->id, m->name,
             strcmp(m->signature, "s") == 0 ? args[0].s : "");
    if (!iface)
        return NULL;
    struct stub_proxy *made = calloc(1, sizeof *made);
    made->iface = iface, made->version = version, made->id = next_id++;
    return made;
}

void *wl_proxy_marshal_flags(void *proxy, uint32_t opcode, const struct wl_interface *iface, uint32_t version,
                             uint32_t flags, ...)
{
    struct stub_proxy *p = proxy;
    union wl_argument args[8] = {{0}};
    int n = 0;
    va_list ap;
    va_start(ap, flags);
    for (const char *c = p->iface->methods[opcode].signature; *c && n < 8; c++) {
        if (*c == 's')
            args[n++].s = va_arg(ap, const char *);
        else if (*c == 'n' || *c == 'o')
            args[n++].o = va_arg(ap, void *);
        else if (*c == 'i' || *c == 'u')
            args[n++].u = va_arg(ap, uint32_t);
    }
    va_end(ap);
    return wl_proxy_marshal_array_flags(proxy, opcode, iface, version, flags, args);
}

const char *wl_proxy_get_class(void *proxy) { return ((struct stub_proxy *)proxy)->iface->name; }
uint32_t wl_proxy_get_version(void *proxy) { return ((struct stub_proxy *)proxy)->version; }
