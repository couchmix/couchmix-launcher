/* A layer/ICD-shaped DSO exporting Vulkan names. None are the loader's
 * entry points. Build -Bsymbolic-functions to expose the genuine addresses
 * to the test without having the ELF linker substitute preload symbols. */
#include "vulkan_fixture.h"
#include <errno.h>
#include <string.h>

int stub_layer_present_calls, stub_layer_resolve_calls;
int stub_layer_create_calls, stub_layer_destroy_calls;
static int other(int x) { return x + 73; }
int vkQueuePresentKHR(void *queue, const struct vk_present_info *info)
{
    stub_layer_present_calls++;
    return 73;
}
int vkCreateSwapchainKHR(void *device, const struct vk_swapchain_info *info,
                         const void *allocator, uint64_t *output)
{
    (void)device;
    (void)info;
    (void)allocator;
    (void)output;
    stub_layer_create_calls++;
    errno = EAGAIN;
    return 73;
}
void vkDestroySwapchainKHR(void *device, uint64_t swapchain, const void *allocator)
{
    (void)device;
    (void)swapchain;
    (void)allocator;
    stub_layer_destroy_calls++;
    errno = EAGAIN;
}
vk_proc vkGetInstanceProcAddr(void *instance, const char *name)
{
    stub_layer_resolve_calls++;
    if (!name)
        return 0;
    if (!strcmp(name, "vkQueuePresentKHR"))
        return (vk_proc)vkQueuePresentKHR;
    if (!strcmp(name, "vkCreateSwapchainKHR"))
        return (vk_proc)vkCreateSwapchainKHR;
    if (!strcmp(name, "vkDestroySwapchainKHR"))
        return (vk_proc)vkDestroySwapchainKHR;
    if (!strcmp(name, "vkGetDeviceProcAddr"))
        return (vk_proc)vkGetDeviceProcAddr;
    return (vk_proc)other;
}
vk_proc vkGetDeviceProcAddr(void *device, const char *name)
{
    return vkGetInstanceProcAddr(device, name);
}
vk_proc vk_icdGetInstanceProcAddr(void *instance, const char *name)
{
    return vkGetInstanceProcAddr(instance, name);
}
vk_proc vk_icdGetPhysicalDeviceProcAddr(void *instance, const char *name)
{
    return vkGetInstanceProcAddr(instance, name);
}
void *stub_layer_export(unsigned i)
{
    void *entries[] = {(void *)vkGetInstanceProcAddr, (void *)vkGetDeviceProcAddr,
                      (void *)vkQueuePresentKHR, (void *)vk_icdGetInstanceProcAddr,
                      (void *)vk_icdGetPhysicalDeviceProcAddr,
                      (void *)vkCreateSwapchainKHR, (void *)vkDestroySwapchainKHR};
    return i < sizeof entries / sizeof entries[0] ? entries[i] : 0;
}
