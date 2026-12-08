/* Instance-only Vulkan layer for unified-memory game consoles. */
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <pthread.h>

#define EXPORT __attribute__((visibility("default")))

/* ── Vulkan physical-device heap clamping (COUCHMIX_VRAM_BUDGET) ───────── */

#define VK_MAX_MEMORY_TYPES 32
#define VK_MAX_MEMORY_HEAPS 16
#define VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT 1000237000

struct vk_memory_type {
    uint32_t property_flags;
    uint32_t heap_index;
};
struct vk_memory_heap {
    uint64_t size;
    uint32_t flags;
};
struct vk_physical_device_memory_properties {
    uint32_t memory_type_count;
    struct vk_memory_type memory_types[VK_MAX_MEMORY_TYPES];
    uint32_t memory_heap_count;
    struct vk_memory_heap memory_heaps[VK_MAX_MEMORY_HEAPS];
};
struct vk_base_out {
    int32_t type;
    struct vk_base_out *next;
};
struct vk_physical_device_memory_properties2 {
    int32_t type;
    void *next;
    struct vk_physical_device_memory_properties memory_properties;
};
struct vk_memory_budget_properties_ext {
    int32_t type;
    void *next;
    uint64_t heap_budget[VK_MAX_MEMORY_HEAPS];
    uint64_t heap_usage[VK_MAX_MEMORY_HEAPS];
};
_Static_assert(sizeof(void *) == 8 &&
               sizeof(struct vk_memory_type) == 8 &&
               sizeof(struct vk_memory_heap) == 16 &&
               offsetof(struct vk_memory_heap, size) == 0 &&
               offsetof(struct vk_memory_heap, flags) == 8 &&
               sizeof(struct vk_physical_device_memory_properties) == 520 &&
               offsetof(struct vk_physical_device_memory_properties, memory_type_count) == 0 &&
               offsetof(struct vk_physical_device_memory_properties, memory_types) == 4 &&
               offsetof(struct vk_physical_device_memory_properties, memory_heap_count) == 260 &&
               offsetof(struct vk_physical_device_memory_properties, memory_heaps) == 264 &&
               sizeof(struct vk_physical_device_memory_properties2) == 536 &&
               offsetof(struct vk_physical_device_memory_properties2, type) == 0 &&
               offsetof(struct vk_physical_device_memory_properties2, next) == 8 &&
               offsetof(struct vk_physical_device_memory_properties2, memory_properties) == 16 &&
               sizeof(struct vk_memory_budget_properties_ext) == 272 &&
               offsetof(struct vk_memory_budget_properties_ext, type) == 0 &&
               offsetof(struct vk_memory_budget_properties_ext, next) == 8 &&
               offsetof(struct vk_memory_budget_properties_ext, heap_budget) == 16 &&
               offsetof(struct vk_memory_budget_properties_ext, heap_usage) == 144,
               "Vulkan memory properties 64-bit ABI");

static uint64_t parse_vram_budget(const char *v)
{
    if (!v || *v < '0' || *v > '9')
        return 0;
    int saved_errno = errno;
    errno = 0;
    char *end = NULL;
    unsigned long long n = strtoull(v, &end, 10);
    int err = errno;
    errno = saved_errno;
    if (end == v || *end != '\0' || err == ERANGE)
        return 0;
    return (uint64_t)n;
}

static void vulkan_clamp_memory_properties(struct vk_physical_device_memory_properties *props,
                                           uint64_t budget)
{
    if (!budget || !props)
        return;
    uint32_t count = props->memory_heap_count;
    if (count > VK_MAX_MEMORY_HEAPS)
        count = VK_MAX_MEMORY_HEAPS;
    for (uint32_t i = 0; i < count; i++) {
        if (props->memory_heaps[i].size > budget)
            props->memory_heaps[i].size = budget;
    }
}

static void vulkan_clamp_memory_properties2(struct vk_physical_device_memory_properties2 *props,
                                            uint64_t budget)
{
    if (!budget || !props)
        return;
    vulkan_clamp_memory_properties(&props->memory_properties, budget);
    uint32_t count = props->memory_properties.memory_heap_count;
    if (count > VK_MAX_MEMORY_HEAPS)
        count = VK_MAX_MEMORY_HEAPS;
    struct vk_base_out *ext = props->next;
    for (int guard = 0; ext && guard < 64; guard++, ext = ext->next) {
        if (ext->type == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT) {
            struct vk_memory_budget_properties_ext *mb =
                (struct vk_memory_budget_properties_ext *)ext;
            for (uint32_t i = 0; i < count; i++) {
                if (mb->heap_budget[i] > budget)
                    mb->heap_budget[i] = budget;
            }
        }
    }
}

/* 64-bit Linux loader-layer ABI from vk_layer.h. The layer does not link
 * libvulkan; each call continues through the next layer in this instance. */
typedef void (*Proc)(void);
typedef Proc (*Resolver)(void *, const char *);
typedef int32_t (*Create)(const struct vk_base_out *, const void *, void **);
typedef void (*Destroy)(void *, const void *);
typedef void (*Memory)(void *, struct vk_physical_device_memory_properties *);
typedef void (*Memory2)(void *, struct vk_physical_device_memory_properties2 *);
struct Link {
    struct Link *next;
    Resolver instance, physical;
};
struct Chain {
    int32_t type;
    const struct Chain *next;
    uint32_t function;
    struct Link *link;
};
struct Negotiation {
    uint32_t type;
    void *next;
    uint32_t version;
    Resolver instance, device, physical;
};
_Static_assert(offsetof(struct Chain, link) == 24 && offsetof(struct Negotiation, instance) == 24,
               "64-bit Vulkan loader interface");

enum Query { MEMORY, MEMORY2, MEMORY2_KHR, QUERY_COUNT };
enum Path { VIA_INSTANCE, VIA_PHYSICAL, PATH_COUNT };
static const char *const names[QUERY_COUNT] = {
    "vkGetPhysicalDeviceMemoryProperties",
    "vkGetPhysicalDeviceMemoryProperties2",
    "vkGetPhysicalDeviceMemoryProperties2KHR",
};

struct Dispatch {
    struct Dispatch *next;
    void *key;
    Resolver resolve[PATH_COUNT];
    Destroy destroy;
    Proc memory[PATH_COUNT][QUERY_COUNT];
    uint64_t budget;
};
static pthread_mutex_t mutex = PTHREAD_MUTEX_INITIALIZER;
static struct Dispatch *instances;

/* Vulkan requires callers to synchronize vkDestroyInstance with other users
 * of that instance. The mutex only protects the list across distinct instances. */
static struct Dispatch *dispatch(void *handle)
{
    if (!handle) return NULL;
    void *key = *(void **)handle;
    pthread_mutex_lock(&mutex);
    struct Dispatch *d = instances;
    while (d && d->key != key) d = d->next;
    pthread_mutex_unlock(&mutex);
    return d;
}

static int32_t create_instance(const struct vk_base_out *info, const void *allocator, void **instance)
{
    if (!info || !instance) return -3;
    struct Chain *chain = (void *)info->next;
    while (chain && !(chain->type == 47 && chain->function == 0))
        chain = (void *)chain->next;
    if (!chain || !chain->link || !chain->link->instance) return -3; /* VK_ERROR_INITIALIZATION_FAILED */
    struct Link *next = chain->link;
    Resolver resolve = next->instance, physical = next->physical;
    Create create = (Create)resolve(NULL, "vkCreateInstance");
    if (!create) return -3;
    struct Dispatch *d = calloc(1, sizeof *d);
    if (!d) return -1; /* VK_ERROR_OUT_OF_HOST_MEMORY */
    chain->link = next->next;
    int32_t result = create(info, allocator, instance);
    if (result || !*instance) {
        free(d);
        return result ? result : -3;
    }
    d->key = *(void **)*instance;
    d->resolve[VIA_INSTANCE] = resolve;
    d->resolve[VIA_PHYSICAL] = physical;
    d->destroy = (Destroy)resolve(*instance, "vkDestroyInstance");
    for (unsigned path = 0; path < PATH_COUNT; ++path) {
        if (!d->resolve[path]) continue;
        for (unsigned query = 0; query < QUERY_COUNT; ++query)
            d->memory[path][query] = d->resolve[path](*instance, names[query]);
    }
    d->budget = parse_vram_budget(getenv("COUCHMIX_VRAM_BUDGET"));
    pthread_mutex_lock(&mutex);
    d->next = instances;
    instances = d;
    pthread_mutex_unlock(&mutex);
    return 0;
}

static void destroy_instance(void *instance, const void *allocator)
{
    if (!instance) return;
    pthread_mutex_lock(&mutex);
    struct Dispatch **link = &instances;
    while (*link && (*link)->key != *(void **)instance) link = &(*link)->next;
    struct Dispatch *d = *link;
    if (d) *link = d->next;
    pthread_mutex_unlock(&mutex);
    if (d) {
        if (d->destroy) d->destroy(instance, allocator);
        free(d);
    }
}

/* The two resolvers can expose different commands or route the same command
 * through different downstream layers. Keep the lookup path in its trampoline. */
static void read_memory(void *device, struct vk_physical_device_memory_properties *p, enum Path path)
{
    struct Dispatch *d = dispatch(device);
    if (!d || !p || !d->memory[path][MEMORY]) return;
    ((Memory)d->memory[path][MEMORY])(device, p);
    vulkan_clamp_memory_properties(p, d->budget);
}

static void read_memory2(void *device, struct vk_physical_device_memory_properties2 *p,
                         enum Path path, enum Query query)
{
    struct Dispatch *d = dispatch(device);
    if (!d || !p || !d->memory[path][query]) return;
    ((Memory2)d->memory[path][query])(device, p);
    vulkan_clamp_memory_properties2(p, d->budget);
}

static void instance_memory(void *dev, struct vk_physical_device_memory_properties *p)
{
    read_memory(dev, p, VIA_INSTANCE);
}

static void physical_memory(void *dev, struct vk_physical_device_memory_properties *p)
{
    read_memory(dev, p, VIA_PHYSICAL);
}

static void instance_memory2(void *dev, struct vk_physical_device_memory_properties2 *p)
{
    read_memory2(dev, p, VIA_INSTANCE, MEMORY2);
}

static void physical_memory2(void *dev, struct vk_physical_device_memory_properties2 *p)
{
    read_memory2(dev, p, VIA_PHYSICAL, MEMORY2);
}

static void instance_memory2_khr(void *dev, struct vk_physical_device_memory_properties2 *p)
{
    read_memory2(dev, p, VIA_INSTANCE, MEMORY2_KHR);
}

static void physical_memory2_khr(void *dev, struct vk_physical_device_memory_properties2 *p)
{
    read_memory2(dev, p, VIA_PHYSICAL, MEMORY2_KHR);
}

static Proc next_proc(struct Dispatch *d, enum Path path, void *instance, const char *name)
{
    static const Proc wrappers[PATH_COUNT][QUERY_COUNT] = {
        [VIA_INSTANCE] = {(Proc)instance_memory, (Proc)instance_memory2, (Proc)instance_memory2_khr},
        [VIA_PHYSICAL] = {(Proc)physical_memory, (Proc)physical_memory2, (Proc)physical_memory2_khr},
    };
    if (!d || !name || !d->resolve[path]) return NULL;
    for (unsigned query = 0; query < QUERY_COUNT; ++query) {
        if (!strcmp(name, names[query]))
            return d->memory[path][query] ? wrappers[path][query] : NULL;
    }
    return d->resolve[path](instance, name);
}

static Proc physical_proc(void *instance, const char *name)
{
    return next_proc(dispatch(instance), VIA_PHYSICAL, instance, name);
}

static Proc instance_proc(void *instance, const char *name)
{
    if (!name) return NULL;
    if (!strcmp(name, "vkGetInstanceProcAddr")) return (Proc)instance_proc;
    if (!strcmp(name, "vkCreateInstance")) return (Proc)create_instance;
    struct Dispatch *d = dispatch(instance);
    if (!d) return NULL;
    if (!strcmp(name, "vkDestroyInstance")) return (Proc)destroy_instance;
    return next_proc(d, VIA_INSTANCE, instance, name);
}

EXPORT int32_t vkNegotiateLoaderLayerInterfaceVersion(struct Negotiation *loader)
{
    if (!loader || loader->type != 1 || loader->version < 2) return -3;
    loader->version = 2;
    loader->instance = instance_proc;
    loader->device = NULL;  /* No device dispatch table or interception. */
    loader->physical = physical_proc;
    return 0;
}
