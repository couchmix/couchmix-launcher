/* The small Vulkan ABI subset used by the loader contract fixtures. */
#ifndef COUCHMIX_VULKAN_FIXTURE_H
#define COUCHMIX_VULKAN_FIXTURE_H
#include <stdint.h>

typedef void (*vk_proc)(void);
typedef vk_proc (*vk_resolver)(void *, const char *);
struct vk_present_info {
    int type;
    const void *next;
    uint32_t wait_count;
    const uint64_t *waits;
    uint32_t swapchain_count;
    const uint64_t *swapchains;
    const uint32_t *indices;
    int *results;
};
typedef int (*vk_present)(void *, const struct vk_present_info *);
struct vk_swapchain_info {
    uint32_t type;
    const void *next;
    uint32_t flags;
    uint64_t surface;
    uint32_t min_image_count;
    uint32_t image_format;
    uint32_t image_color_space;
    struct {
        uint32_t width, height;
    } extent;
    uint32_t image_array_layers;
    uint32_t image_usage;
    uint32_t image_sharing_mode;
    uint32_t queue_family_index_count;
    const uint32_t *queue_family_indices;
    uint32_t pre_transform;
    uint32_t composite_alpha;
    uint32_t present_mode;
    uint32_t clipped;
    uint64_t old_swapchain;
};
typedef int (*vk_create_swapchain)(void *, const struct vk_swapchain_info *,
                                   const void *, uint64_t *);
typedef void (*vk_destroy_swapchain)(void *, uint64_t, const void *);

vk_proc vkGetInstanceProcAddr(void *, const char *);
vk_proc vkGetDeviceProcAddr(void *, const char *);
int vkQueuePresentKHR(void *, const struct vk_present_info *);
int vkCreateSwapchainKHR(void *, const struct vk_swapchain_info *, const void *,
                         uint64_t *);
void vkDestroySwapchainKHR(void *, uint64_t, const void *);

#define VK_TEST_SUBOPTIMAL 1000001003
#define VK_TEST_OUT_OF_DATE (-1000001004)
#define VK_TEST_DEVICE_LOST (-4)
#define VK_TEST_SURFACE_LOST (-1000000000)
#endif
