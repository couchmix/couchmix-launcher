/* PulseAudio ABI fixture. No server or audio device is required. */
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

struct pulse_spec { int format; uint32_t rate; uint8_t channels; };
typedef void (*free_fn)(void *);
struct stub_stream {
    struct pulse_spec spec;
    int direction, state;
    void *begin;
};

_Atomic int stub_pulse_calls;
_Atomic int stub_pulse_queries;
int stub_pulse_fail_next, stub_pulse_defer_free;
int stub_pulse_fail_connect, stub_pulse_connect_calls;
int stub_pulse_last_seek, stub_pulse_last_copied;
int64_t stub_pulse_last_offset;
size_t stub_pulse_last_size;
unsigned char stub_pulse_last[65536];
const void *stub_pulse_original;
static struct { void *ptr; free_fn cb; } pending[32];
static int npending;

void *stub_pulse_stream(int format, uint32_t rate, uint8_t channels, int direction)
{
    struct stub_stream *s = calloc(1, sizeof *s);
    s->spec = (struct pulse_spec){format, rate, channels};
    s->direction = direction;
    s->state = 2;
    return s;
}

void stub_pulse_state(void *ptr, int state) { ((struct stub_stream *)ptr)->state = state; }
void stub_pulse_release(void)
{
    for (int i = 0; i < npending; i++)
        pending[i].cb(pending[i].ptr);
    npending = 0;
}
const struct pulse_spec *pa_stream_get_sample_spec(const void *ptr)
{
    atomic_fetch_add(&stub_pulse_queries, 1);
    return &((const struct stub_stream *)ptr)->spec;
}
int pa_stream_get_state(const void *ptr)
{
    atomic_fetch_add(&stub_pulse_queries, 1);
    return ((const struct stub_stream *)ptr)->state;
}

int pa_stream_write(void *ptr, const void *data, size_t bytes, free_fn free_cb, int64_t offset, int seek)
{
    atomic_fetch_add(&stub_pulse_calls, 1);
    struct stub_stream *s = ptr;
    if (stub_pulse_fail_next) {
        stub_pulse_fail_next = 0;
        return -17;
    }
    if (s->state != 2 || s->direction != 1)
        return -15;
    if (s->begin && (data != s->begin || free_cb))
        return -22;
    if (bytes > sizeof stub_pulse_last || bytes % (2u * s->spec.channels) ||
        offset % (2u * s->spec.channels) || seek < 0 || seek > 3)
        return -22;
    stub_pulse_last_size = bytes;
    stub_pulse_last_offset = offset;
    stub_pulse_last_seek = seek;
    stub_pulse_last_copied = data != stub_pulse_original;
    memcpy(stub_pulse_last, data, bytes);
    if (free_cb) {
        if (stub_pulse_defer_free) {
            if (npending >= 32)
                abort();
            pending[npending].ptr = (void *)data;
            pending[npending++].cb = free_cb;
        } else {
            free_cb((void *)data);
        }
    }
    if (s->begin) {
        free(s->begin);
        s->begin = NULL;
    }
    return 0;
}

void *pa_stream_new(void *context, const char *name, const struct pulse_spec *spec, const void *map)
{
    return stub_pulse_stream(spec->format, spec->rate, spec->channels, 1);
}
void *pa_stream_new_with_proplist(void *context, const char *name, const struct pulse_spec *spec,
                                const void *map, void *props)
{
    return stub_pulse_stream(spec->format, spec->rate, spec->channels, 1);
}
int pa_stream_disconnect(void *ptr)
{
    struct stub_stream *s = ptr;
    s->state = 4;
    return 0;
}
int pa_stream_connect_playback(void *ptr, const char *device, const void *attr,
                               int flags, const void *volume, void *sync_stream)
{
    stub_pulse_connect_calls++;
    if (stub_pulse_fail_connect) {
        stub_pulse_fail_connect = 0;
        return -15;
    }
    ((struct stub_stream *)ptr)->direction = 1;
    return 0;
}
int pa_stream_begin_write(void *ptr, void **data, size_t *bytes)
{
    struct stub_stream *s = ptr;
    if (s->begin)
        return -15;
    s->begin = malloc(*bytes);
    *data = s->begin;
    return s->begin ? 0 : -12;
}
int pa_stream_cancel_write(void *ptr)
{
    struct stub_stream *s = ptr;
    free(s->begin);
    s->begin = NULL;
    return 0;
}
