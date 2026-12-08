/* Exercise loader negotiation and the per-instance chain without needing a GPU. */
#include "../vram_layer.c"
#include <assert.h>
#include <stdio.h>

struct Handle {
    void *dispatch;
    unsigned tag;
};
static struct Handle handles[3];
static unsigned created, destroyed;

static int32_t next_create(const struct vk_base_out *info, const void *allocator, void **instance)
{
    struct Chain *chain = (void *)info->next;
    assert(chain->link == NULL);
    assert(created < 3);
    handles[created] = (struct Handle){ &handles[created], created + 1 };
    *instance = &handles[created++];
    return 0;
}

static void next_destroy(void *instance, const void *allocator)
{
    assert(instance == &handles[1 - destroyed]);
    destroyed++;
}

static void next_memory(void *device, struct vk_physical_device_memory_properties *p)
{
    const struct Handle *handle = device;
    p->memory_heap_count = 2;
    p->memory_heaps[0].size = handle->tag * 1024;
    p->memory_heaps[1].size = 4;
}

static void next_memory2(void *device, struct vk_physical_device_memory_properties2 *p)
{
    next_memory(device, &p->memory_properties);
    struct vk_base_out *ext = p->next;
    while (ext) {
        if (ext->type == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT) {
            struct vk_memory_budget_properties_ext *b = (void *)ext;
            b->heap_budget[0] = 400;
            b->heap_usage[0] = 11;
        }
        ext = ext->next;
    }
}

static void next_physical_memory(void *device, struct vk_physical_device_memory_properties *p)
{
    next_memory(device, p);
    p->memory_heaps[1].size = 7;
}

static void next_physical_memory2(void *device, struct vk_physical_device_memory_properties2 *p)
{
    next_memory2(device, p);
    p->memory_properties.memory_heaps[1].size = 8;
}

static void next_physical_khr(void *device, struct vk_physical_device_memory_properties2 *p)
{
    next_memory2(device, p);
    p->memory_properties.memory_heaps[1].size = 9;
}

static Proc next_physical(void *instance, const char *name)
{
    if (!strcmp(name, "vkGetPhysicalDeviceMemoryProperties")) return (Proc)next_physical_memory;
    if (!strcmp(name, "vkGetPhysicalDeviceMemoryProperties2")) return (Proc)next_physical_memory2;
    if (!strcmp(name, "vkGetPhysicalDeviceMemoryProperties2KHR") && instance == &handles[0])
        return (Proc)next_physical_khr;
    return NULL;
}

static Proc next_resolve(void *instance, const char *name)
{
    if (!strcmp(name, "vkCreateInstance")) return (Proc)next_create;
    if (!strcmp(name, "vkDestroyInstance") && instance != &handles[2]) return (Proc)next_destroy;
    if (!strcmp(name, "vkGetPhysicalDeviceMemoryProperties")) return (Proc)next_memory;
    if (!strcmp(name, "vkGetPhysicalDeviceMemoryProperties2")) return (Proc)next_memory2;
    if (!strcmp(name, "vkGetPhysicalDeviceMemoryProperties2KHR") && instance == &handles[1])
        return (Proc)next_memory2;
    return NULL;
}

int main(void)
{
    struct Negotiation negotiation = {.type = 1, .version = 1};
    assert(vkNegotiateLoaderLayerInterfaceVersion(&negotiation) < 0);
    negotiation.version = 7;
    assert(vkNegotiateLoaderLayerInterfaceVersion(&negotiation) == 0 && negotiation.version == 2);
    Resolver resolve = negotiation.instance;
    Create create = (Create)resolve(NULL, "vkCreateInstance");
    assert(!resolve(NULL, NULL));
    assert(!resolve(NULL, "vkDestroyInstance"));
    assert(!negotiation.physical(NULL, "vkGetPhysicalDeviceMemoryProperties2"));
    struct Handle foreign = { &foreign, 0 };
    assert(!resolve(&foreign, "vkDestroyInstance"));
    struct Chain invalid = {.type = 47};
    struct vk_base_out info = {.type = 1, .next = (void *)&invalid};
    void *ignored = NULL;
    assert(create(NULL, NULL, &ignored) == -3);
    assert(create(&info, NULL, NULL) == -3);
    assert(create(&info, NULL, &ignored) == -3);
    struct Link empty = {0};
    invalid.link = &empty;
    assert(create(&info, NULL, &ignored) == -3);

    void *instances_under_test[2];
    for (unsigned i = 0; i < 2; i++) {
        struct Link link = {.instance = next_resolve, .physical = next_physical};
        struct Chain chain = {.type = 47, .link = &link};
        struct vk_base_out create_info = {.type = 1, .next = (void *)&chain};
        setenv("COUCHMIX_VRAM_BUDGET", i ? "bad" : "128", 1);
        assert(create(&create_info, NULL, &instances_under_test[i]) == 0);
    }
    for (unsigned i = 0; i < 2; i++) {
        void *instance = instances_under_test[i];
        assert(!resolve(instance, NULL));
        assert(!negotiation.physical(instance, NULL));
        struct Handle physical = handles[i]; /* Same dispatch key, different handle. */
        struct vk_physical_device_memory_properties props = {0};
        Memory mem = (Memory)resolve(instance, "vkGetPhysicalDeviceMemoryProperties");
        mem(&physical, &props);
        assert(props.memory_heaps[0].size == (i ? 2048 : 128) && props.memory_heaps[1].size == 4);
        struct vk_memory_budget_properties_ext budget = {.type = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT};
        struct vk_base_out unknown = {.type = 1234, .next = (void *)&budget};
        struct vk_physical_device_memory_properties2 props2 = {.next = &unknown};
        Memory2 core = (Memory2)resolve(instance, "vkGetPhysicalDeviceMemoryProperties2");
        core(&physical, &props2);
        assert(props2.memory_properties.memory_heaps[0].size == props.memory_heaps[0].size);
        assert(budget.heap_budget[0] == (i ? 400 : 128) && budget.heap_usage[0] == 11);
        assert(props2.memory_properties.memory_heaps[1].size == 4);
        Memory physical_mem = (Memory)negotiation.physical(instance, "vkGetPhysicalDeviceMemoryProperties");
        physical_mem(&physical, &props);
        assert(props.memory_heaps[0].size == (i ? 2048 : 128) && props.memory_heaps[1].size == 7);
        Memory2 physical_core = (Memory2)negotiation.physical(instance, "vkGetPhysicalDeviceMemoryProperties2");
        physical_core(&physical, &props2);
        assert(props2.memory_properties.memory_heaps[1].size == 8);
        assert(budget.heap_budget[0] == (i ? 400 : 128) && budget.heap_usage[0] == 11);
        Memory2 instance_khr = (Memory2)resolve(instance, "vkGetPhysicalDeviceMemoryProperties2KHR");
        Memory2 khr = (Memory2)negotiation.physical(instance, "vkGetPhysicalDeviceMemoryProperties2KHR");
        if (!i) {
            assert(khr != NULL && instance_khr == NULL);
            khr(&physical, &props2);
            assert(budget.heap_budget[0] == 128 && props2.memory_properties.memory_heaps[1].size == 9);
        } else {
            assert(khr == NULL && instance_khr != NULL);
            instance_khr(&physical, &props2);
            assert(budget.heap_budget[0] == 400 && props2.memory_properties.memory_heaps[1].size == 4);
        }
        /* Missing inputs or dispatch records never reach the downstream ICD. */
        mem(NULL, &props);
        mem(&foreign, &props);
        physical_mem(&physical, NULL);
        core(NULL, &props2);
        physical_core(&physical, NULL);
    }
    for (unsigned i = 2; i-- > 0;) {
        void *instance = instances_under_test[i];
        Destroy destroy = (Destroy)resolve(instance, "vkDestroyInstance");
        destroy(NULL, NULL);
        destroy(instance, NULL);
        assert(!resolve(instance, "vkGetPhysicalDeviceMemoryProperties"));
    }
    assert(destroyed == 2);
    /* Even a malformed downstream chain with no destructor or physical
     * resolver releases our own dispatch record. */
    struct Link no_physical = {.instance = next_resolve};
    struct Chain chain = {.type = 47, .link = &no_physical};
    info.next = (void *)&chain;
    assert(create(&info, NULL, &ignored) == 0);
    assert(!negotiation.physical(ignored, "vkGetPhysicalDeviceMemoryProperties"));
    Destroy destroy = (Destroy)resolve(ignored, "vkDestroyInstance");
    destroy(ignored, NULL);
    assert(!resolve(ignored, "vkDestroyInstance"));
    puts("Vulkan layer negotiation and dispatch passed");
    return 0;
}
