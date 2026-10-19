/* Loader-boundary contract, no Vulkan headers, driver or GPU required.
 * Run under LD_PRELOAD with the fake libvulkan.so.1 and layer paths.
 * Default build opens the loader RTLD_LOCAL, like stock Godot's Volk.
 * VULKAN_TEST_DIRECT additionally links that loader and exercises the
 * exported symbols. The optional final "inactive" argument omits the
 * heartbeat/control environment and checks inert preload behavior.
 * Each invocation execs itself once so the shim sees the intended FDs. */
#define _GNU_SOURCE
#include "vulkan_fixture.h"
#include <dlfcn.h>
#include <errno.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static int fails, inactive, heartbeat, control;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: ", __LINE__); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

static void *need(void *lib, const char *name)
{
    void *p = dlsym(lib, name);
    if (!p) {
        fprintf(stderr, "Vulkan test missing %s: %s\n", name, dlerror());
        exit(2);
    }
    return p;
}
static void env_fd(const char *name, int fd)
{
    char value[32];
    snprintf(value, sizeof value, "%d", fd);
    setenv(name, value, 1);
}
static double now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000.0 + t.tv_nsec / 1000000.0;
}
/* A blocking wait is not the main-loop checkpoint under test. */
static void wait_ms(int ms) { poll(NULL, 0, ms); }

static unsigned seen[256];
static char hb_buffer[8192];
static size_t hb_used;
static unsigned long long last_frame;
static unsigned last_width, last_height;
static void collect(int ms)
{
    double deadline = now_ms() + ms;
    for (;;) {
        char *nl;
        while ((nl = memchr(hb_buffer, '\n', hb_used))) {
            size_t n = (size_t)(nl - hb_buffer);
            if (n) {
                unsigned char kind = hb_buffer[0];
                seen[kind]++;
                if (kind == 'F') {
                    unsigned long long frame = 0;
                    CHECK(sscanf(hb_buffer, "F %llu", &frame) == 1 && frame == last_frame + 1,
                          "presentation frame sequence changed: %.*s", (int)n, hb_buffer);
                    last_frame = frame;
                } else if (kind == 'D') {
                    CHECK(sscanf(hb_buffer, "D %u %u", &last_width, &last_height) == 2,
                          "malformed dimensions: %.*s", (int)n, hb_buffer);
                }
            }
            memmove(hb_buffer, nl + 1, hb_used - n - 1);
            hb_used -= n + 1;
        }
        int left = (int)(deadline - now_ms());
        if (left <= 0)
            return;
        struct pollfd p = {heartbeat, POLLIN, 0};
        int rc = poll(&p, 1, left);
        if (rc < 0 && errno == EINTR)
            continue;
        if (rc <= 0)
            return;
        ssize_t n = read(heartbeat, hb_buffer + hb_used, sizeof hb_buffer - hb_used - 1);
        if (n <= 0)
            return;
        hb_used += n;
        hb_buffer[hb_used] = 0;
    }
}
static int wait_kind(char kind, unsigned before)
{
    double deadline = now_ms() + 1500;
    do {
        collect(20);
        if (seen[(unsigned char)kind] > before)
            return 1;
    } while (now_ms() < deadline);
    return 0;
}

static struct vk_present_info info;
static int results[2];
static int *driver_result, *driver_slots, *export_calls, *device_calls, *bad_dispatch;
static void **last_queue;
static const struct vk_present_info **last_info;
static unsigned expected_frames;

static void present_case_slots(vk_present fn, void *queue, int result, int first_result)
{
    struct vk_present_info original = info;
    int before = export_calls[0] + export_calls[1] + device_calls[0] + device_calls[1];
    results[0] = results[1] = -999;
    *driver_result = result;
    driver_slots[0] = first_result;
    driver_slots[1] = VK_TEST_SUBOPTIMAL;
    int returned = fn(queue, &info), saved_errno = errno;
    CHECK(returned == result, "present result %d was changed", result);
    CHECK(saved_errno == EAGAIN, "present errno was changed");
    CHECK(*last_queue == queue && *last_info == &info && !memcmp(&info, &original, sizeof info),
          "presentation arguments or input structure changed");
    CHECK(info.results ? results[0] == first_result && results[1] == VK_TEST_SUBOPTIMAL :
                         results[0] == -999 && results[1] == -999,
          "per-swapchain outputs changed");
    CHECK(export_calls[0] + export_calls[1] + device_calls[0] + device_calls[1] == before + 1,
          "present was dropped or forwarded more than once");
    if (!inactive && (result == 0 || result == VK_TEST_SUBOPTIMAL))
        expected_frames++;
    collect(30);
    CHECK(seen['F'] == expected_frames, "result %d: expected %u F lines, got %u", result,
          expected_frames, seen['F']);
}
static void present_case(vk_present fn, void *queue, int result)
{
    present_case_slots(fn, queue, result, 0);
}

static void layer_contract(void *layer)
{
    static const char *names[] = {"vkGetInstanceProcAddr", "vkGetDeviceProcAddr", "vkQueuePresentKHR",
                                 "vk_icdGetInstanceProcAddr", "vk_icdGetPhysicalDeviceProcAddr",
                                 "vkCreateSwapchainKHR", "vkDestroySwapchainKHR"};
    void *(*original)(unsigned) = need(layer, "stub_layer_export");
    for (unsigned i = 0; i < sizeof names / sizeof names[0]; i++) {
        dlerror();
        void *p = dlsym(layer, names[i]);
        const char *error = dlerror();
        CHECK(p == original(i), "layer/ICD export %s was substituted", names[i]);
        CHECK(error == NULL, "successful layer/ICD lookup left dlerror: %s", error ? error : "");
    }
    vk_resolver gipa = need(layer, names[0]);
    vk_resolver gdpa = (vk_resolver)gipa((void *)0x1234, names[1]);
    CHECK((void *)gdpa == original(1), "layer's nested resolver was substituted");
    vk_present present = (vk_present)gdpa((void *)0x5678, names[2]);
    CHECK((void *)present == original(2) && present(NULL, NULL) == 73,
          "layer's own present did not pass through");
    vk_create_swapchain create = (vk_create_swapchain)gdpa((void *)0x5678, names[5]);
    vk_destroy_swapchain destroy = (vk_destroy_swapchain)gipa((void *)0x1234, names[6]);
    uint64_t output = 0x55;
    CHECK((void *)create == original(5) && create(NULL, NULL, NULL, &output) == 73 && output == 0x55,
          "layer's swapchain create was substituted");
    CHECK((void *)destroy == original(6), "layer's swapchain destroy was substituted");
    destroy(NULL, output, NULL);
}

static void *(*marshal_cursor)(void *, uint32_t, const void *, uint32_t, uint32_t, void *);
static void cursor_hint(void)
{
    /* wl_shm_pool.create_buffer(new_id, offset, width, height, stride, format).
     * Godot's otherwise hidden cursor creates a 128x128 buffer on the Pi. */
    union { void *pointer; int32_t integer; } args[6] = {{0}};
    args[2].integer = args[3].integer = 128;
    args[4].integer = 512;
    marshal_cursor((void *)"wl_shm_pool", 0, NULL, 1, 0, args);
}

struct swapchain_fixture {
    int *result, *creates, *destroys;
    uint64_t *next_handle, *last_destroyed;
    void **create_device, **destroy_device;
    const struct vk_swapchain_info **create_info;
    const void **allocator;
    uint64_t **output;
};

static void create_case(struct swapchain_fixture *f, vk_create_swapchain fn, void *device,
                        struct vk_swapchain_info *create, uint64_t handle, int result)
{
    struct vk_swapchain_info original = *create;
    int allocator_cookie = 87, calls = *f->creates;
    unsigned dimensions = seen['D'];
    uint64_t output = 0xdeaddead;
    *f->result = result;
    *f->next_handle = handle;
    int returned = fn(device, create, &allocator_cookie, &output), saved_errno = errno;
    CHECK(returned == result && saved_errno == EAGAIN, "create changed result or errno");
    CHECK(*f->creates == calls + 1 && *f->create_device == device && *f->create_info == create &&
          *f->allocator == &allocator_cookie && *f->output == &output &&
          !memcmp(create, &original, sizeof original), "create arguments changed or call was duplicated");
    CHECK(output == (result == 0 ? handle : 0xdeaddead), "create output changed");
    collect(10);
    CHECK(seen['D'] == dimensions, "creation reported dimensions before the swapchain was presented");
}

static void destroy_case(struct swapchain_fixture *f, vk_destroy_swapchain fn, void *device, uint64_t handle)
{
    int allocator_cookie = 93, calls = *f->destroys;
    unsigned dimensions = seen['D'];
    fn(device, handle, &allocator_cookie);
    int saved_errno = errno;
    CHECK(*f->destroys == calls + 1 && *f->destroy_device == device && *f->last_destroyed == handle &&
          *f->allocator == &allocator_cookie && saved_errno == EAGAIN,
          "destroy arguments or errno changed, or call was duplicated");
    collect(10);
    CHECK(seen['D'] == dimensions, "destruction invented new dimensions");
}

static void extent_case(vk_present fn, void *queue, int result, int first_result,
                        unsigned width, unsigned height, unsigned change)
{
    unsigned dimensions = seen['D'];
    present_case_slots(fn, queue, result, first_result);
    CHECK(seen['D'] == dimensions + (inactive ? 0 : change),
          "extent %ux%u: expected %u new D lines, got %u", width, height,
          inactive ? 0 : change, seen['D'] - dimensions);
    CHECK(inactive ? seen['D'] == 0 : last_width == width && last_height == height,
          "expected dimensions %ux%u, got %ux%u", width, height, last_width, last_height);
}

static void swapchain_contract(void *loader, void *instance, void **devices, void **queues,
                               vk_resolver gipa, vk_resolver gdpa, vk_present *present)
{
    struct swapchain_fixture f = {
        .result = need(loader, "stub_vk_create_result"), .creates = need(loader, "stub_vk_create_calls"),
        .destroys = need(loader, "stub_vk_destroy_calls"), .next_handle = need(loader, "stub_vk_new_swapchain"),
        .last_destroyed = need(loader, "stub_vk_last_destroyed"),
        .create_device = need(loader, "stub_vk_last_create_device"),
        .destroy_device = need(loader, "stub_vk_last_destroy_device"),
        .create_info = need(loader, "stub_vk_last_create_info"), .allocator = need(loader, "stub_vk_last_allocator"),
        .output = need(loader, "stub_vk_last_output"),
    };
    vk_create_swapchain create_handle = need(loader, "vkCreateSwapchainKHR");
    vk_destroy_swapchain destroy_handle = need(loader, "vkDestroySwapchainKHR");
    vk_create_swapchain create_instance = (vk_create_swapchain)gipa(instance, "vkCreateSwapchainKHR");
    vk_destroy_swapchain destroy_instance = (vk_destroy_swapchain)gipa(instance, "vkDestroySwapchainKHR");
    vk_create_swapchain create_device = (vk_create_swapchain)gdpa(devices[0], "vkCreateSwapchainKHR");
    vk_destroy_swapchain destroy_device = (vk_destroy_swapchain)gdpa(devices[0], "vkDestroySwapchainKHR");
    int *unavailable = need(loader, "stub_vk_no_swapchain");
    *unavailable = 1;
    CHECK(gipa(instance, "vkCreateSwapchainKHR") == NULL && gipa(instance, "vkDestroySwapchainKHR") == NULL &&
          gdpa(devices[0], "vkCreateSwapchainKHR") == NULL && gdpa(devices[0], "vkDestroySwapchainKHR") == NULL,
          "unsupported swapchain commands acquired wrappers");
    *unavailable = 0;
    marshal_cursor = need(loader, "wl_proxy_marshal_array_flags");

    struct vk_present_info original = info;
    uint64_t chains[] = {0x10, 0x20};
    uint32_t families[] = {3, 7};
    int extension = 42;
    struct vk_swapchain_info create = {
        .type = 1000001000, .next = &extension, .flags = 7, .surface = 0x123456,
        .min_image_count = 3, .image_format = 44, .image_color_space = 0, .extent = {1920, 1080},
        .image_array_layers = 1, .image_usage = 0x10, .image_sharing_mode = 1,
        .queue_family_index_count = 2, .queue_family_indices = families,
        .pre_transform = 1, .composite_alpha = 1, .present_mode = 2, .clipped = 1,
    };
    info.swapchains = chains;
    create_case(&f, create_handle, devices[0], &create, 0x10, 0);
    create.extent.width = 1280; create.extent.height = 720;
    create_case(&f, create_instance, devices[1], &create, 0x20, 0);
    create.extent.width = 4096; create.extent.height = 2160;
    create_case(&f, create_device, devices[0], &create, 0x30, VK_TEST_DEVICE_LOST);
    chains[0] = 0x30; chains[1] = 0x10;
    extent_case(present[0], queues[0], 0, 0, 0, 0, 0); /* failed create stays unknown; second chain ignored */

    cursor_hint();
    collect(20);
    CHECK(inactive ? seen['D'] == 0 : seen['D'] == 1 && last_width == 128 && last_height == 128,
          "fixture did not reproduce the initial cursor-buffer hint");
    chains[0] = 0x10; chains[1] = 0x20;
    extent_case(present[0], queues[0], 0, 0, 1920, 1080, 1);
    extent_case(present[0], queues[0], VK_TEST_SUBOPTIMAL, 0, 1920, 1080, 0);
    unsigned dimensions = seen['D'];
    cursor_hint();
    collect(20);
    CHECK(seen['D'] == dimensions, "cursor creation replaced authoritative Vulkan dimensions");

    chains[0] = 0x20; chains[1] = 0x10;
    extent_case(present[1], queues[1], VK_TEST_OUT_OF_DATE, 0, 1920, 1080, 0);
    extent_case(present[1], queues[1], VK_TEST_SUBOPTIMAL, VK_TEST_OUT_OF_DATE, 1920, 1080, 0);
    extent_case(present[1], queues[1], VK_TEST_SUBOPTIMAL, VK_TEST_SUBOPTIMAL, 1280, 720, 1);
    info.results = NULL;
    extent_case(present[1], queues[1], 0, 0, 1280, 720, 0);
    info.results = results;
    /* A failed recreation must retain the original mapping. */
    create_case(&f, create_device, devices[0], &create, 0x10, VK_TEST_DEVICE_LOST);
    chains[0] = 0x10;
    extent_case(present[0], queues[0], 0, 0, 1920, 1080, 1);
    create.extent.width = 960; create.extent.height = 540; create.old_swapchain = 0x10;
    create_case(&f, create_device, devices[0], &create, 0x30, 0);
    chains[0] = 0x30;
    extent_case(present[0], queues[0], 0, 0, 960, 540, 1);
    chains[0] = 0x10;
    extent_case(present[0], queues[0], 0, 0, 1920, 1080, 1); /* old remains until destroy */
    chains[0] = 0x30;
    extent_case(present[0], queues[0], 0, 0, 960, 540, 1);
    destroy_case(&f, destroy_handle, devices[0], 0x10);
    chains[0] = 0x10;
    extent_case(present[0], queues[0], 0, 0, 960, 540, 0); /* no stale entry */

    create.old_swapchain = 0; create.extent.width = 800; create.extent.height = 600;
    create_case(&f, create_handle, devices[0], &create, 0x10, 0); /* reused handle, new extent */
    extent_case(present[0], queues[0], 0, 0, 800, 600, 1);
    create.extent.width = 640; create.extent.height = 480;
    create_case(&f, create_instance, devices[1], &create, 0x10, 0); /* same value, another device */
    chains[0] = 0x30;
    extent_case(present[0], queues[0], 0, 0, 960, 540, 1);
    chains[0] = 0x10;
    extent_case(present[0], queues[0], 0, 0, 960, 540, 0); /* ambiguous handle: don't guess */
    destroy_case(&f, destroy_instance, devices[1], 0x10);
    extent_case(present[0], queues[0], 0, 0, 800, 600, 1); /* other device's entry remains */
    destroy_case(&f, destroy_instance, devices[1], 0x20);
    destroy_case(&f, destroy_device, devices[0], 0x30);
    destroy_case(&f, destroy_handle, devices[0], 0x10);
    cursor_hint();
    collect(20);
    CHECK(inactive ? seen['D'] == 0 : last_width == 128 && last_height == 128,
          "destroying the last swapchain did not restore Wayland size hints");
    extent_case(present[0], queues[0], 0, 0, 128, 128, 0);

    /* Leave one live presented chain for the pause/late-cursor checks. */
    info = original;
    create.extent.width = 1920; create.extent.height = 1080;
#ifdef VULKAN_TEST_DIRECT
    create_case(&f, vkCreateSwapchainKHR, devices[0], &create, info.swapchains[0], 0);
    create_case(&f, vkCreateSwapchainKHR, devices[1], &create, 0x99, 0);
    destroy_case(&f, vkDestroySwapchainKHR, devices[1], 0x99);
#else
    create_case(&f, create_handle, devices[0], &create, info.swapchains[0], 0);
#endif
    extent_case(present[0], queues[0], 0, 0, 1920, 1080, 1);
}

struct writer { vk_present fn; void *queue; _Atomic int done; int result; };
static void *write_frame(void *arg)
{
    struct writer *w = arg;
    w->result = w->fn(w->queue, &info);
    atomic_store(&w->done, 1);
    return NULL;
}
static void lifecycle(vk_present present, void *queue, int quit)
{
    unsigned suspended = seen['S'], resumed = seen['R'];
    CHECK(write(control, "S", 1) == 1, "cannot send pause");
    wait_ms(50); /* control thread is started by the first successful frame */
    struct writer w = {.fn = present, .queue = queue};
    pthread_t t;
    *driver_result = 0;
    CHECK(pthread_create(&t, NULL, write_frame, &w) == 0, "cannot start presentation thread");
    expected_frames++;
    CHECK(wait_kind('S', suspended), "pause did not report S");
    collect(60);
    CHECK(!atomic_load(&w.done), "presentation returned while paused");
    CHECK(seen['F'] == expected_frames, "paused frame was missing or counted twice");
    if (marshal_cursor) {
        unsigned dimensions = seen['D'];
        cursor_hint();
        collect(20);
        CHECK(seen['D'] == dimensions && last_width == 1920 && last_height == 1080,
              "a late cursor replaced the paused Vulkan dimensions");
    }
    CHECK(write(control, quit ? "Q" : "R", 1) == 1, "cannot release pause");
    double deadline = now_ms() + 1500;
    while (!atomic_load(&w.done) && now_ms() < deadline)
        wait_ms(10);
    if (!atomic_load(&w.done)) {
        fprintf(stderr, "Vulkan presentation did not release on %s\n", quit ? "quit" : "resume");
        exit(1);
    }
    pthread_join(t, NULL);
    CHECK(w.result == 0, "pause changed presentation return code");
    collect(30);
    CHECK(seen['R'] == resumed + !quit, "quit/resume acknowledgement changed");
}

int main(int argc, char **argv)
{
    if (argc < 3 || argc > 4)
        return 2;
    inactive = argc == 4 && !strcmp(argv[3], "inactive");
    if (!getenv("TEST_VULKAN_REEXEC")) {
        int h[2], c[2];
        if (pipe(h) || pipe(c))
            return 2;
        unsetenv("COUCHMIX_HEARTBEAT_FD");
        unsetenv("COUCHMIX_CONTROL_FD");
        if (!inactive) {
            env_fd("COUCHMIX_HEARTBEAT_FD", h[1]);
            env_fd("COUCHMIX_CONTROL_FD", c[0]);
        }
        env_fd("TEST_VULKAN_HEARTBEAT", h[0]);
        env_fd("TEST_VULKAN_CONTROL", c[1]);
        setenv("TEST_VULKAN_REEXEC", "1", 1);
        execv("/proc/self/exe", argv);
        return 2;
    }
    alarm(15);
    heartbeat = atoi(getenv("TEST_VULKAN_HEARTBEAT"));
    control = atoi(getenv("TEST_VULKAN_CONTROL"));
    void *layer = dlopen(argv[2], RTLD_NOW | RTLD_LOCAL);
    CHECK(layer != NULL, "cannot load fake layer: %s", dlerror());
    if (!layer)
        return 1;
    layer_contract(layer); /* must not poison resolution before loader exists */
    void *loader = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    CHECK(loader != NULL, "cannot load fake system loader: %s", dlerror());
    if (!loader)
        return 1;
    layer_contract(layer); /* nor after the real loader has become available */

    void *(*get_instance)(void) = need(loader, "stub_vk_instance");
    void *(*get_device)(unsigned) = need(loader, "stub_vk_device");
    void *(*get_queue)(unsigned) = need(loader, "stub_vk_queue");
    void *(*get_unrelated)(void) = need(loader, "stub_vk_unrelated");
    void *(*get_device_present)(unsigned) = need(loader, "stub_vk_device_present");
    void *instance = get_instance(), *devices[] = {get_device(0), get_device(1)};
    void *queues[] = {get_queue(0), get_queue(1)};
    void **last_instance = need(loader, "stub_vk_last_instance");
    void **last_device = need(loader, "stub_vk_last_device");
    char *last_name = need(loader, "stub_vk_last_name");
    driver_result = need(loader, "stub_vk_result");
    driver_slots = need(loader, "stub_vk_result_slots");
    export_calls = need(loader, "stub_vk_export_calls");
    device_calls = need(loader, "stub_vk_device_calls");
    bad_dispatch = need(loader, "stub_vk_bad_dispatch");
    last_queue = need(loader, "stub_vk_last_queue");
    last_info = need(loader, "stub_vk_last_info");
    int *no_present = need(loader, "stub_vk_no_present");
    CHECK(get_device_present(0) != get_device_present(1), "fixture must supply distinct device PFNs");

    uint64_t waits[] = {0x123, 0x456}, swapchains[] = {0xabc, 0xdef};
    uint32_t indices[] = {2, 1};
    int extension = 99;
    info = (struct vk_present_info){1000001001, &extension, 2, waits, 2, swapchains, indices, results};
    vk_resolver gipa = need(loader, "vkGetInstanceProcAddr");
    vk_resolver gdpa = need(loader, "vkGetDeviceProcAddr");
    vk_present direct_present = need(loader, "vkQueuePresentKHR");
    CHECK(gipa(NULL, "vkQueuePresentKHR") == NULL, "unavailable global lookup acquired a wrapper");
    CHECK(gipa(instance, "vkNotAvailable") == NULL && gdpa(devices[0], "vkNotAvailable") == NULL,
          "unknown lookup acquired a wrapper");
    CHECK((void *)gipa(instance, "vkUnrelatedCommand") == get_unrelated() &&
          (void *)gdpa(devices[1], "vkUnrelatedCommand") == get_unrelated(), "unrelated command changed");
    CHECK(*last_instance == instance && *last_device == devices[1] && !strcmp(last_name, "vkUnrelatedCommand"),
          "resolver arguments were changed");
    int (*unrelated)(int, int) = (void *)gdpa(devices[0], "vkUnrelatedCommand");
    CHECK(unrelated(7, 11) == 228, "unrelated command call was changed");
    *no_present = 1;
    CHECK(gdpa(devices[0], "vkQueuePresentKHR") == NULL, "NULL device present result was replaced");
    *no_present = 0;
    CHECK(dlsym(loader, "vkMissingExport") == NULL, "missing dlsym export was fabricated");

    vk_resolver nested_gipa = (vk_resolver)gipa(instance, "vkGetInstanceProcAddr");
    vk_resolver nested_gdpa = (vk_resolver)nested_gipa(instance, "vkGetDeviceProcAddr");
    vk_resolver twice_gdpa = (vk_resolver)nested_gdpa(devices[0], "vkGetDeviceProcAddr");
    vk_present device_present[] = {(vk_present)twice_gdpa(devices[0], "vkQueuePresentKHR"),
                                  (vk_present)nested_gdpa(devices[1], "vkQueuePresentKHR")};
    vk_present instance_present = (vk_present)gipa(instance, "vkQueuePresentKHR");
    present_case(direct_present, queues[0], VK_TEST_OUT_OF_DATE);
    CHECK(seen['I'] == 0, "failed first presentation initialized heartbeat");
    present_case(direct_present, queues[0], 0);
    present_case(instance_present, queues[1], VK_TEST_SUBOPTIMAL);
    present_case(device_present[0], queues[0], 0);
    present_case(device_present[1], queues[1], 0);
    present_case(device_present[0], queues[0], VK_TEST_OUT_OF_DATE);
    present_case(device_present[1], queues[1], VK_TEST_DEVICE_LOST);
    present_case(direct_present, queues[0], VK_TEST_SURFACE_LOST);
#ifdef VULKAN_TEST_DIRECT
    vk_resolver linked_gdpa = (vk_resolver)vkGetInstanceProcAddr(instance, "vkGetDeviceProcAddr");
    present_case((vk_present)linked_gdpa(devices[1], "vkQueuePresentKHR"), queues[1], 0);
    present_case((vk_present)vkGetDeviceProcAddr(devices[0], "vkQueuePresentKHR"), queues[0], 0);
    present_case(vkQueuePresentKHR, queues[1], 0);
#endif
    swapchain_contract(loader, instance, devices, queues, gipa, gdpa, device_present);
    if (inactive) {
        CHECK(write(control, "S", 1) == 1, "cannot send inactive pause");
        wait_ms(50);
        present_case(device_present[0], queues[0], 0);
        CHECK(!seen['I'] && !seen['F'] && !seen['S'] && !seen['R'] && !seen['D'],
              "inactive preload emitted heartbeat");
    } else {
        CHECK(seen['I'] == 1, "loader path did not initialize heartbeat exactly once");
        lifecycle(device_present[0], queues[0], 0);
        lifecycle(device_present[1], queues[1], 1);
        CHECK(device_calls[0] == 0 && device_calls[1] == 0,
              "shim forwarded through device PFNs instead of the loader trampoline");
    }
    CHECK(export_calls[0] > 0 && export_calls[1] > 0 && !*bad_dispatch,
          "loader did not dispatch both device queues correctly");
    printf("Vulkan shim test (%s, %s): %s\n",
#ifdef VULKAN_TEST_DIRECT
           "linked",
#else
           "RTLD_LOCAL",
#endif
           inactive ? "inactive" : "active", fails ? "FAILED" : "ok");
    return !!fails;
}
