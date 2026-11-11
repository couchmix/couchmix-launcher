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

/* ── OpenAL ── contexts are ints 1..4 as pointers; devices any pointer.
 * stub_al_in_call, if set, is called from each of the calls the shim makes
 * as it pauses (as OpenAL Soft's take its ListLock). */

#define AL_GAIN 0x100A
float stub_al_gain[5] = {1, 1, 1, 1, 1};
int stub_al_gain_sets, stub_al_pauses, stub_al_resumes;
int stub_al_stray_sets; /* gain set with no thread context: the game's current one's */
void (*stub_al_in_call)(void);
void *stub_al_paused[4];          /* devices paused now */
void *stub_al_current;            /* alcMakeContextCurrent's */
float stub_al_gain_at_pause = -1; /* the last device paused: its contexts' loudest gain then */
static __thread void *thread_ctx;
static int contexts;
static void *context_dev[5];

void *alcCreateContext(void *dev, const int *attrs)
{
    if (contexts == 4)
        return NULL;
    context_dev[++contexts] = dev;
    return (void *)(intptr_t)contexts;
}
void alcDestroyContext(void *ctx)
{
    if ((intptr_t)ctx > 0 && (intptr_t)ctx <= contexts)
        context_dev[(intptr_t)ctx] = NULL;
}
char alcCloseDevice(void *dev) { return 1; }
char alcMakeContextCurrent(void *ctx)
{
    stub_al_current = ctx;
    return 1;
}
void *stub_al_thread_ctx(void) { return thread_ctx; }
/* ctx destroyed behind the shim's back, as by another thread mid-fade. */
void stub_al_forget(void *ctx) { context_dev[(intptr_t)ctx] = NULL; }
static void in_call(void)
{
    if (stub_al_in_call)
        stub_al_in_call();
}

static void *ctx_now(void) { return thread_ctx ? thread_ctx : stub_al_current; }
void alListenerf(int param, float v)
{
    in_call();
    if (param == AL_GAIN && ctx_now())
        stub_al_gain[(intptr_t)ctx_now()] = v, stub_al_gain_sets++, stub_al_stray_sets += !thread_ctx;
}
void alGetListenerf(int param, float *v)
{
    in_call();
    if (param == AL_GAIN && ctx_now())
        *v = stub_al_gain[(intptr_t)ctx_now()];
}

void *stub_no_pause_device = (void *)0xbad; /* a device without ALC_SOFT_pause_device */
char alcIsExtensionPresent(void *dev, const char *name)
{
    in_call();
    if (!strcmp(name, "ALC_EXT_thread_local_context"))
        return 1;
    return !strcmp(name, "ALC_SOFT_pause_device") && dev != stub_no_pause_device;
}

static void pause_device(void *dev)
{
    stub_al_pauses++;
    stub_al_gain_at_pause = 0;
    for (int c = 1; c <= contexts; c++)
        if (context_dev[c] == dev && stub_al_gain[c] > stub_al_gain_at_pause)
            stub_al_gain_at_pause = stub_al_gain[c];
    for (int i = 0; i < 4; i++)
        if (!stub_al_paused[i]) {
            stub_al_paused[i] = dev;
            break;
        }
}
static void resume_device(void *dev)
{
    stub_al_resumes++;
    for (int i = 0; i < 4; i++)
        if (stub_al_paused[i] == dev)
            stub_al_paused[i] = NULL;
}
static char set_thread_context(void *ctx)
{
    in_call();
    if (ctx && (intptr_t)ctx <= contexts && !context_dev[(intptr_t)ctx])
        return 0; /* destroyed: ALC_INVALID_CONTEXT */
    thread_ctx = ctx;
    return 1;
}
static void *get_thread_context(void)
{
    in_call();
    return thread_ctx;
}

void *alcGetProcAddress(void *dev, const char *name)
{
    if (!strcmp(name, "alcDevicePauseSOFT"))
        return (void *)pause_device;
    if (!strcmp(name, "alcDeviceResumeSOFT"))
        return (void *)resume_device;
    if (!strcmp(name, "alcSetThreadContext"))
        return (void *)set_thread_context;
    if (!strcmp(name, "alcGetThreadContext"))
        return (void *)get_thread_context;
    return NULL;
}
