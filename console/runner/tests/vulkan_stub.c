/* Fake system loader. Build with SONAME libvulkan.so.1 and
 * -Bsymbolic-functions so resolver results name this fixture's functions.
 * The exported present trampoline dispatches both queues; each device
 * resolver instead returns a distinct function valid for only that device. */
#include "vulkan_fixture.h"
#include <errno.h>
#include <stddef.h>
#include <string.h>

static int instance, devices[2], queues[2];
int stub_vk_export_calls[2], stub_vk_device_calls[2], stub_vk_bad_dispatch;
int stub_vk_result, stub_vk_result_slots[2], stub_vk_no_present;
int stub_vk_create_result, stub_vk_create_calls, stub_vk_destroy_calls;
int stub_vk_no_swapchain;
uint64_t stub_vk_new_swapchain = 0x10001, stub_vk_last_destroyed;
void *stub_vk_last_create_device, *stub_vk_last_destroy_device;
const struct vk_swapchain_info *stub_vk_last_create_info;
const void *stub_vk_last_allocator;
uint64_t *stub_vk_last_output;
void *stub_vk_last_queue, *stub_vk_last_instance, *stub_vk_last_device;
const struct vk_present_info *stub_vk_last_info;
char stub_vk_last_name[80];

void *stub_vk_instance(void) { return &instance; }
void *stub_vk_device(unsigned i) { return i < 2 ? &devices[i] : NULL; }
void *stub_vk_queue(unsigned i) { return i < 2 ? &queues[i] : NULL; }
static int queue_index(void *queue)
{
    return queue == &queues[0] ? 0 : queue == &queues[1] ? 1 : -1;
}
static int present(void *queue, const struct vk_present_info *info)
{
    stub_vk_last_queue = queue;
    stub_vk_last_info = info;
    for (unsigned i = 0; info && info->results && i < info->swapchain_count && i < 2; i++)
        info->results[i] = stub_vk_result_slots[i];
    errno = EAGAIN;
    return stub_vk_result;
}
int vkQueuePresentKHR(void *queue, const struct vk_present_info *info)
{
    int i = queue_index(queue);
    if (i < 0) {
        stub_vk_bad_dispatch++;
        return VK_TEST_DEVICE_LOST;
    }
    stub_vk_export_calls[i]++;
    return present(queue, info);
}
static int device_present_0(void *queue, const struct vk_present_info *info)
{
    stub_vk_device_calls[0]++;
    if (queue != &queues[0])
        stub_vk_bad_dispatch++;
    return present(queue, info);
}
static int device_present_1(void *queue, const struct vk_present_info *info)
{
    stub_vk_device_calls[1]++;
    if (queue != &queues[1])
        stub_vk_bad_dispatch++;
    return present(queue, info);
}
int vkCreateSwapchainKHR(void *device, const struct vk_swapchain_info *info,
                         const void *allocator, uint64_t *output)
{
    stub_vk_create_calls++;
    stub_vk_last_create_device = device;
    stub_vk_last_create_info = info;
    stub_vk_last_allocator = allocator;
    stub_vk_last_output = output;
    if (stub_vk_create_result == 0 && output)
        *output = stub_vk_new_swapchain;
    errno = EAGAIN;
    return stub_vk_create_result;
}
void vkDestroySwapchainKHR(void *device, uint64_t swapchain, const void *allocator)
{
    stub_vk_destroy_calls++;
    stub_vk_last_destroy_device = device;
    stub_vk_last_destroyed = swapchain;
    stub_vk_last_allocator = allocator;
    errno = EAGAIN;
}
static int unrelated(int a, int b) { return a * 31 + b; }
void *stub_vk_unrelated(void) { return (void *)unrelated; }
void *stub_vk_device_present(unsigned i)
{
    return i == 0 ? (void *)device_present_0 : (void *)device_present_1;
}
static void remember(const char *name)
{
    size_t n = name ? strlen(name) : 0;
    if (n >= sizeof stub_vk_last_name)
        n = sizeof stub_vk_last_name - 1;
    if (n)
        memcpy(stub_vk_last_name, name, n);
    stub_vk_last_name[n] = 0;
}
vk_proc vkGetInstanceProcAddr(void *handle, const char *name)
{
    stub_vk_last_instance = handle;
    remember(name);
    if (!name || !strcmp(name, "vkNotAvailable"))
        return NULL;
    if (!strcmp(name, "vkGetInstanceProcAddr"))
        return (vk_proc)vkGetInstanceProcAddr;
    if (!handle)
        return NULL; /* unavailable instance/device commands must stay NULL */
    if (!strcmp(name, "vkGetDeviceProcAddr"))
        return (vk_proc)vkGetDeviceProcAddr;
    if (!strcmp(name, "vkQueuePresentKHR"))
        return (vk_proc)vkQueuePresentKHR;
    if (!strcmp(name, "vkCreateSwapchainKHR"))
        return stub_vk_no_swapchain ? NULL : (vk_proc)vkCreateSwapchainKHR;
    if (!strcmp(name, "vkDestroySwapchainKHR"))
        return stub_vk_no_swapchain ? NULL : (vk_proc)vkDestroySwapchainKHR;
    if (!strcmp(name, "vkUnrelatedCommand"))
        return (vk_proc)unrelated;
    return NULL;
}
vk_proc vkGetDeviceProcAddr(void *device, const char *name)
{
    stub_vk_last_device = device;
    remember(name);
    if (!name || (stub_vk_no_present && !strcmp(name, "vkQueuePresentKHR")))
        return NULL;
    if (!strcmp(name, "vkQueuePresentKHR"))
        return device == &devices[0] ? (vk_proc)device_present_0 : (vk_proc)device_present_1;
    if (!strcmp(name, "vkCreateSwapchainKHR"))
        return stub_vk_no_swapchain ? NULL : (vk_proc)vkCreateSwapchainKHR;
    if (!strcmp(name, "vkDestroySwapchainKHR"))
        return stub_vk_no_swapchain ? NULL : (vk_proc)vkDestroySwapchainKHR;
    if (!strcmp(name, "vkGetDeviceProcAddr"))
        return (vk_proc)vkGetDeviceProcAddr;
    if (!strcmp(name, "vkUnrelatedCommand"))
        return (vk_proc)unrelated;
    return NULL;
}

/* Minimal Wayland dispatch for the cursor-buffer dimension regression. */
const char *wl_proxy_get_class(const void *proxy)
{
    return proxy;
}
uint32_t wl_proxy_get_version(const void *proxy)
{
    (void)proxy;
    return 1;
}
void *wl_proxy_marshal_array_flags(void *proxy, uint32_t opcode,
                                   const void *interface, uint32_t version,
                                   uint32_t flags, void *args)
{
    (void)proxy;
    (void)opcode;
    (void)interface;
    (void)version;
    (void)flags;
    (void)args;
    return NULL;
}
