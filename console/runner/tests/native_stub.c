/* A stand-in for what a game that isn't SDL's links, for the shim's
 * native, local and scale tests: eglSwapBuffers; libwayland-client's
 * request calls (its wl_proxy_marshal_flags reaches
 * wl_proxy_marshal_array_flags through the PLT, as the real one does, so
 * the shim sees both) and its listeners and dispatchers; OpenAL Soft's
 * contexts, their listener gain, ALC_SOFT_pause_device and
 * ALC_EXT_thread_local_context. It records what reached it. The local
 * test loads it under libwayland-client's and OpenAL's sonames. */
#include <poll.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

int stub_swaps;
unsigned int eglSwapBuffers(void *dpy, void *surface)
{
    stub_swaps++;
    return 1;
}

void stub_library_idle(void)
{
    struct timespec ts = {0, 10000000};
    poll(NULL, 0, 0);
    nanosleep(&ts, NULL);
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

/* "<id>.<request>(<args>) " for each request: strings, numbers, objects
 * by id or nil, new ids left out; "<id>.~ " for a proxy destroyed with no
 * request (wl_proxy_destroy). */
char stub_wl_log[4096];
static int next_id = 10;

static void log_args(char *out, size_t size, const char *sig, union wl_argument *args)
{
    int k = 0;
    out[0] = 0;
    for (const char *c = sig; *c; c++) {
        size_t l = strlen(out);
        if (*c == 'n') {
            k++;
            continue;
        }
        if (!strchr("soui", *c))
            continue;
        if (l)
            snprintf(out + l, size - l, ","), l++;
        if (*c == 's')
            snprintf(out + l, size - l, "%s", args[k].s ? args[k].s : "nil");
        else if (*c == 'o' && args[k].o)
            snprintf(out + l, size - l, "%d", ((struct stub_proxy *)args[k].o)->id);
        else if (*c == 'o')
            snprintf(out + l, size - l, "nil");
        else if (*c == 'u')
            snprintf(out + l, size - l, "%u", args[k].u);
        else
            snprintf(out + l, size - l, "%d", args[k].i);
        k++;
    }
}

void *wl_proxy_marshal_array_flags(void *proxy, uint32_t opcode, const struct wl_interface *iface, uint32_t version,
                                   uint32_t flags, union wl_argument *args)
{
    struct stub_proxy *p = proxy;
    const struct wl_message *m = &p->iface->methods[opcode];
    char a[256];
    log_args(a, sizeof a, m->signature, args);
    size_t n = strlen(stub_wl_log);
    snprintf(stub_wl_log + n, sizeof stub_wl_log - n, "%d.%s(%s) ", p->id, m->name, a);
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
static void stub_forget_listener(void *proxy);
void wl_proxy_destroy(void *proxy)
{
    size_t n = strlen(stub_wl_log);
    snprintf(stub_wl_log + n, sizeof stub_wl_log - n, "%d.~ ", ((struct stub_proxy *)proxy)->id);
    stub_forget_listener(proxy);
}
uint32_t wl_proxy_get_version(void *proxy) { return ((struct stub_proxy *)proxy)->version; }

/* Listeners and dispatchers, as libwayland-client keeps them: one per
 * proxy, a second add refused; wl_proxy_get_listener says the proxy's
 * implementation, a listener's table or a dispatcher's data.
 * stub_listener() and stub_dispatcher() are what an event would be
 * dispatched to (what libwayland-client calls), whatever
 * wl_proxy_get_listener says. */
typedef int (*stub_dispatcher_fn)(const void *, void *, uint32_t, const void *, void *);
static struct {
    void *proxy;
    const void *impl;
    stub_dispatcher_fn dispatcher;
    void *data;
} listeners[64];

static int stub_add(void *proxy, const void *impl, stub_dispatcher_fn dispatcher, void *data)
{
    for (int i = 0; i < 64; i++)
        if (listeners[i].proxy == proxy)
            return -1;
    for (int i = 0; i < 64; i++)
        if (!listeners[i].proxy) {
            listeners[i].proxy = proxy, listeners[i].impl = impl, listeners[i].dispatcher = dispatcher;
            listeners[i].data = data;
            return 0;
        }
    return -1;
}

int wl_proxy_add_listener(void *proxy, void (**impl)(void), void *data) { return stub_add(proxy, impl, NULL, data); }

int wl_proxy_add_dispatcher(void *proxy, stub_dispatcher_fn dispatcher, const void *impl, void *data)
{
    return stub_add(proxy, impl, dispatcher, data);
}

const void *wl_proxy_get_listener(void *proxy)
{
    for (int i = 0; i < 64; i++)
        if (listeners[i].proxy == proxy)
            return listeners[i].impl;
    return NULL;
}

void (**stub_listener(void *proxy, void **data))(void)
{
    for (int i = 0; i < 64; i++)
        if (listeners[i].proxy == proxy && !listeners[i].dispatcher) {
            *data = listeners[i].data;
            return (void (**)(void))listeners[i].impl;
        }
    return NULL;
}

stub_dispatcher_fn stub_dispatcher(void *proxy, const void **impl)
{
    for (int i = 0; i < 64; i++)
        if (listeners[i].proxy == proxy && listeners[i].dispatcher) {
            *impl = listeners[i].impl;
            return listeners[i].dispatcher;
        }
    return NULL;
}

/* A proxy gone (wl_proxy_destroy, below): its listener with it. */
static void stub_forget_listener(void *proxy)
{
    for (int i = 0; i < 64; i++)
        if (listeners[i].proxy == proxy)
            listeners[i].proxy = NULL;
}
