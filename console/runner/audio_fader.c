/* A persistent native PipeWire client owned by the supervisor. Only the
 * loopback's playback node is controlled; player and game volumes are separate. */
#include <pipewire/pipewire.h>
#include <spa/param/props.h>
#include <spa/pod/builder.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct fader {
    struct pw_main_loop *loop;
    struct pw_core *core;
    struct pw_registry *registry;
    struct pw_node *node;
    uint32_t node_id;
    int pending;
    bool done, failed;
};

static void global(void *data, uint32_t id, uint32_t perms, const char *type,
                   uint32_t version, const struct spa_dict *props)
{
    struct fader *f = data;
    if (strcmp(type, PW_TYPE_INTERFACE_Node) != 0 || props == NULL || f->node != NULL)
        return;
    const char *name = spa_dict_lookup(props, PW_KEY_NODE_NAME);
    if (name && strcmp(name, "couchmix-game-bus-out") == 0) {
        f->node = pw_registry_bind(f->registry, id, type, SPA_MIN(version, (uint32_t)PW_VERSION_NODE), 0);
        f->node_id = id;
    }
}

static void removed(void *data, uint32_t id)
{
    struct fader *f = data;
    if (f->node && f->node_id == id) {
        pw_proxy_destroy((struct pw_proxy *)f->node);
        f->node = NULL;
    }
}

static void done(void *data, uint32_t id, int seq)
{
    struct fader *f = data;
    if (id == PW_ID_CORE && f->pending == seq)
        f->done = true;
}

static void error(void *data, uint32_t id, int seq, int res, const char *message)
{
    struct fader *f = data;
    f->failed = true;
}

static const struct pw_registry_events registry_events = {
    PW_VERSION_REGISTRY_EVENTS, .global = global, .global_remove = removed
};
static const struct pw_core_events core_events = {
    PW_VERSION_CORE_EVENTS, .done = done, .error = error
};

/* The parent also bounds every exchange, including a stopped or stuck daemon. */
static bool sync_core(struct fader *f)
{
    struct pw_loop *loop = pw_main_loop_get_loop(f->loop);
    f->done = false;
    f->pending = pw_core_sync(f->core, PW_ID_CORE, 0);
    while (f->pending >= 0 && !f->done && !f->failed) {
        int res = pw_loop_iterate(loop, 150);
        if (res < 0 && res != -EINTR)
            return false;
        if (res == 0)
            return false;
    }
    return f->done && !f->failed;
}

static bool set_volume(struct fader *f, char cmd, int ms)
{
    uint8_t buffer[256];
    struct spa_pod_builder b = SPA_POD_BUILDER_INIT(buffer, sizeof buffer);
    struct spa_pod_frame frame;
    spa_pod_builder_push_object(&b, &frame, SPA_TYPE_OBJECT_Props, SPA_PARAM_Props);
    spa_pod_builder_add(&b, SPA_PROP_mute, SPA_POD_Bool(cmd == 'M'),
                        SPA_PROP_volume, SPA_POD_Float(cmd == 'U' || cmd == 'O' ? 1.0f : 0.0f), 0);
    if (ms > 0) {
        /* PipeWire 1.4's audioconvert schedules these changes inside the
         * audio quantum. Eight samples is about 0.17 ms at 48 kHz. */
        spa_pod_builder_add(&b, SPA_PROP_volumeRampTime, SPA_POD_Int(ms),
                            SPA_PROP_volumeRampStepSamples, SPA_POD_Int(8), 0);
    }
    struct spa_pod *param = spa_pod_builder_pop(&b, &frame);
    return pw_node_set_param(f->node, SPA_PARAM_Props, 0, param) >= 0 && sync_core(f);
}

int main(void)
{
    struct fader f = {0};
    struct spa_hook core_hook, reg_hook;
    pw_init(NULL, NULL);
    if (!(f.loop = pw_main_loop_new(NULL)))
        return 1;
    struct pw_loop *loop = pw_main_loop_get_loop(f.loop);
    struct pw_context *context = pw_context_new(loop, NULL, 0);
    if (!context || !(f.core = pw_context_connect(context, NULL, 0)))
        return 1;
    pw_core_add_listener(f.core, &core_hook, &core_events, &f);
    f.registry = pw_core_get_registry(f.core, PW_VERSION_REGISTRY, 0);
    if (!f.registry)
        return 1;
    pw_registry_add_listener(f.registry, &reg_hook, &registry_events, &f);

    pw_loop_enter(loop);
    char line[32], cmd;
    int ms;
    struct pollfd fds[] = {{STDIN_FILENO, POLLIN, 0}, {pw_loop_get_fd(loop), POLLIN, 0}};
    while (!f.failed) {
        if (poll(fds, 2, -1) < 0) {
            if (errno == EINTR)
                continue;
            break;
        }
        if (fds[1].revents)
            pw_loop_iterate(loop, 0);
        if (!fds[0].revents)
            continue;
        if (!fgets(line, sizeof line, stdin))
            break;
        if (sscanf(line, "%c %d", &cmd, &ms) != 2 || !strchr("OUDM", cmd) || ms < 0 || ms > 1000)
            break;
        if (!sync_core(&f))
            break;
        bool ok = f.node && set_volume(&f, cmd, ms);
        if (putchar(ok ? '1' : '0') == EOF || fflush(stdout) != 0)
            break;
    }
    pw_loop_leave(loop);
    if (f.node)
        pw_proxy_destroy((struct pw_proxy *)f.node);
    pw_proxy_destroy((struct pw_proxy *)f.registry);
    pw_core_disconnect(f.core);
    pw_context_destroy(context);
    pw_main_loop_destroy(f.loop);
    pw_deinit();
    return 0;
}
