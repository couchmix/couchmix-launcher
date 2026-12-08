/* Vulkan physical-device heap clamping tests for COUCHMIX_VRAM_BUDGET.
 *
 * Build modes:
 *   1. -DSHIM_VRAM_PORTABLE_MAIN (linked with shim.c compiled under
 *      -DCOUCHMIX_VRAM_PORTABLE_TEST): runs on both macOS and Linux, testing
 *      shim.c's _Static_assert ABI checks, parse_vram_budget(),
 *      vulkan_clamp_memory_properties(), and vulkan_clamp_memory_properties2()
 *      including VK_EXT_memory_budget and arbitrary pNext chains.
 *   2. -DSHIM_VRAM_STUB_LOADER (-shared -Wl,-soname,libvulkan.so.1
 *      -Wl,-Bsymbolic-functions): fake system Vulkan loader exporting 1.0/1.1
 *      memory-property trampolines and keeping KHR hidden behind
 *      vkGetInstanceProcAddr, matching Khronos libvulkan.so.1 on Linux.
 *   3. -DSHIM_VRAM_STUB_LAYER (-shared -Wl,-Bsymbolic-functions): fake Vulkan
 *      layer/ICD DSO verifying layer lookups pass through untouched.
 *   4. Default (and -DSHIM_VRAM_TEST_DIRECT linked against libvulkan.so.1):
 *      Linux LD_PRELOAD end-to-end test across unset/0/invalid/standalone/
 *      heartbeat-active modes, RTLD_LOCAL dlopen, dlsym, vkGetInstanceProcAddr,
 *      and direct PLT calls.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define VK_MAX_MEMORY_TYPES 32
#define VK_MAX_MEMORY_HEAPS 16
#define VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_PROPERTIES_2 1000059006
#define VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT 1000237000

typedef void (*vk_proc)(void);
typedef vk_proc (*vk_resolver)(void *, const char *);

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
struct vk_other_ext {
    int32_t type;
    void *next;
    uint64_t payload[2];
};
struct vk_present_info {
    uint32_t type;
    const void *next;
    uint32_t wait_count;
    const uint64_t *waits;
    uint32_t swapchain_count;
    const uint64_t *swapchains;
    const uint32_t *indices;
    int32_t *results;
};

typedef void (*vk_get_mem_props_fn)(void *, struct vk_physical_device_memory_properties *);
typedef void (*vk_get_mem_props2_fn)(void *, struct vk_physical_device_memory_properties2 *);
typedef int (*vk_present_fn)(void *, const struct vk_present_info *);

/* Representative unified-memory SBC values (ROCK 5C: ~1967 MiB RAM, 1350 MiB budget). */
#define RAW_HEAP0_BYTES UINT64_C(2062548992)
#define RAW_HEAP1_BYTES UINT64_C(268435456)
#define RAW_HEAP2_BYTES UINT64_C(1415577600)
#define TEST_BUDGET_BYTES UINT64_C(1415577600)
#define RAW_EXT_BUDGET0 UINT64_C(1992294400)
#define RAW_EXT_BUDGET1 UINT64_C(209715200)
#define RAW_EXT_BUDGET2 UINT64_C(943718400)
#define RAW_EXT_USAGE0 UINT64_C(1572864000)
#define RAW_EXT_USAGE1 UINT64_C(33554432)
#define RAW_EXT_USAGE2 UINT64_C(104857600)
#define UNUSED_SENTINEL UINT64_C(0xdeadbeefcafebabe)

#if defined(SHIM_VRAM_PORTABLE_MAIN) || defined(SHIM_VRAM_STUB_LOADER) || defined(SHIM_VRAM_STUB_LAYER)
static void populate_raw_props(struct vk_physical_device_memory_properties *p)
{
    memset(p, 0, sizeof *p);
    p->memory_type_count = 4;
    for (uint32_t i = 0; i < VK_MAX_MEMORY_TYPES; i++) {
        p->memory_types[i].property_flags = 0x10u + i;
        p->memory_types[i].heap_index = i % 3u;
    }
    p->memory_heap_count = 3;
    p->memory_heaps[0] = (struct vk_memory_heap){RAW_HEAP0_BYTES, 0x1u};
    p->memory_heaps[1] = (struct vk_memory_heap){RAW_HEAP1_BYTES, 0x3u};
    p->memory_heaps[2] = (struct vk_memory_heap){RAW_HEAP2_BYTES, 0x0u};
    for (uint32_t i = 3; i < VK_MAX_MEMORY_HEAPS; i++)
        p->memory_heaps[i] = (struct vk_memory_heap){UNUSED_SENTINEL, 0x77u};
}

static void populate_raw_props2(struct vk_physical_device_memory_properties2 *p2)
{
    populate_raw_props(&p2->memory_properties);
    struct vk_other_ext *ext = p2->next;
    while (ext) {
        if (ext->type == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT) {
            struct vk_memory_budget_properties_ext *mb =
                (struct vk_memory_budget_properties_ext *)ext;
            mb->heap_budget[0] = RAW_EXT_BUDGET0;
            mb->heap_budget[1] = RAW_EXT_BUDGET1;
            mb->heap_budget[2] = RAW_EXT_BUDGET2;
            mb->heap_usage[0] = RAW_EXT_USAGE0;
            mb->heap_usage[1] = RAW_EXT_USAGE1;
            mb->heap_usage[2] = RAW_EXT_USAGE2;
            for (uint32_t i = 3; i < VK_MAX_MEMORY_HEAPS; i++) {
                mb->heap_budget[i] = UNUSED_SENTINEL;
                mb->heap_usage[i] = UNUSED_SENTINEL ^ UINT64_C(0x1111);
            }
        }
        ext = ext->next;
    }
}
#endif

/* ── Mode 2: fake libvulkan.so.1 ────────────────────────────────────────── */
#if defined(SHIM_VRAM_STUB_LOADER)

static int stub_instance, stub_phys_dev, stub_device, stub_queue;
int stub_mem_calls, stub_mem2_calls, stub_mem2_khr_calls, stub_present_calls;
void *stub_last_phys_dev;

void *stub_vram_instance(void) { return &stub_instance; }
void *stub_vram_phys_dev(void) { return &stub_phys_dev; }
void *stub_vram_device(void) { return &stub_device; }
void *stub_vram_queue(void) { return &stub_queue; }

void vkGetPhysicalDeviceMemoryProperties(void *phys_dev,
                                         struct vk_physical_device_memory_properties *props)
{
    stub_mem_calls++;
    stub_last_phys_dev = phys_dev;
    if (props)
        populate_raw_props(props);
    errno = EAGAIN;
}

void vkGetPhysicalDeviceMemoryProperties2(void *phys_dev,
                                          struct vk_physical_device_memory_properties2 *props)
{
    stub_mem2_calls++;
    stub_last_phys_dev = phys_dev;
    if (props)
        populate_raw_props2(props);
    errno = EAGAIN;
}

/* Hidden (not exported in .dynsym), matching Khronos libvulkan.so.1 on Linux:
 * engines reach it solely via vkGetInstanceProcAddr. */
static void hidden_mem_props2_khr(void *phys_dev,
                                  struct vk_physical_device_memory_properties2 *props)
{
    stub_mem2_khr_calls++;
    stub_last_phys_dev = phys_dev;
    if (props)
        populate_raw_props2(props);
    errno = EAGAIN;
}

int vkQueuePresentKHR(void *queue, const struct vk_present_info *info)
{
    (void)queue;
    (void)info;
    stub_present_calls++;
    errno = EAGAIN;
    return 0;
}

vk_proc vkGetDeviceProcAddr(void *device, const char *name);

vk_proc vkGetInstanceProcAddr(void *instance, const char *name)
{
    if (!name)
        return NULL;
    if (strcmp(name, "vkGetInstanceProcAddr") == 0)
        return (vk_proc)vkGetInstanceProcAddr;
    if (!instance)
        return NULL;
    if (strcmp(name, "vkGetDeviceProcAddr") == 0)
        return (vk_proc)vkGetDeviceProcAddr;
    if (strcmp(name, "vkQueuePresentKHR") == 0)
        return (vk_proc)vkQueuePresentKHR;
    if (strcmp(name, "vkGetPhysicalDeviceMemoryProperties") == 0)
        return (vk_proc)vkGetPhysicalDeviceMemoryProperties;
    if (strcmp(name, "vkGetPhysicalDeviceMemoryProperties2") == 0)
        return (vk_proc)vkGetPhysicalDeviceMemoryProperties2;
    if (strcmp(name, "vkGetPhysicalDeviceMemoryProperties2KHR") == 0)
        return (vk_proc)hidden_mem_props2_khr;
    return NULL;
}

vk_proc vkGetDeviceProcAddr(void *device, const char *name)
{
    if (!device || !name)
        return NULL;
    if (strcmp(name, "vkGetDeviceProcAddr") == 0)
        return (vk_proc)vkGetDeviceProcAddr;
    if (strcmp(name, "vkQueuePresentKHR") == 0)
        return (vk_proc)vkQueuePresentKHR;
    /* Physical-device commands are instance-level: vkGetDeviceProcAddr returns NULL. */
    return NULL;
}

/* ── Mode 3: fake layer.so ──────────────────────────────────────────────── */
#elif defined(SHIM_VRAM_STUB_LAYER)

int stub_layer_mem_calls;

void vkGetPhysicalDeviceMemoryProperties(void *phys_dev,
                                         struct vk_physical_device_memory_properties *props)
{
    (void)phys_dev;
    stub_layer_mem_calls++;
    if (props)
        populate_raw_props(props);
}

void vkGetPhysicalDeviceMemoryProperties2(void *phys_dev,
                                          struct vk_physical_device_memory_properties2 *props)
{
    (void)phys_dev;
    stub_layer_mem_calls++;
    if (props)
        populate_raw_props2(props);
}

void vkGetPhysicalDeviceMemoryProperties2KHR(void *phys_dev,
                                             struct vk_physical_device_memory_properties2 *props)
{
    (void)phys_dev;
    stub_layer_mem_calls++;
    if (props)
        populate_raw_props2(props);
}

int vkQueuePresentKHR(void *queue, const struct vk_present_info *info)
{
    (void)queue;
    (void)info;
    return 73;
}

vk_proc vkGetDeviceProcAddr(void *device, const char *name);

vk_proc vkGetInstanceProcAddr(void *instance, const char *name)
{
    (void)instance;
    if (!name)
        return NULL;
    if (strcmp(name, "vkGetPhysicalDeviceMemoryProperties") == 0)
        return (vk_proc)vkGetPhysicalDeviceMemoryProperties;
    if (strcmp(name, "vkGetPhysicalDeviceMemoryProperties2") == 0)
        return (vk_proc)vkGetPhysicalDeviceMemoryProperties2;
    if (strcmp(name, "vkGetPhysicalDeviceMemoryProperties2KHR") == 0)
        return (vk_proc)vkGetPhysicalDeviceMemoryProperties2KHR;
    if (strcmp(name, "vkGetDeviceProcAddr") == 0)
        return (vk_proc)vkGetDeviceProcAddr;
    if (strcmp(name, "vkQueuePresentKHR") == 0)
        return (vk_proc)vkQueuePresentKHR;
    return NULL;
}

vk_proc vkGetDeviceProcAddr(void *device, const char *name)
{
    return vkGetInstanceProcAddr(device, name);
}

void *stub_layer_vram_export(unsigned i)
{
    void *entries[] = {
        (void *)vkGetInstanceProcAddr,
        (void *)vkGetPhysicalDeviceMemoryProperties,
        (void *)vkGetPhysicalDeviceMemoryProperties2,
        (void *)vkGetPhysicalDeviceMemoryProperties2KHR,
    };
    return i < sizeof entries / sizeof entries[0] ? entries[i] : NULL;
}

/* ── Shared verification helpers for Modes 1 & 4 ────────────────────────── */
#else

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: ", __LINE__); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

static void verify_props(const struct vk_physical_device_memory_properties *p, uint64_t budget,
                         const char *label)
{
    uint64_t want0 = budget && RAW_HEAP0_BYTES > budget ? budget : RAW_HEAP0_BYTES;
    uint64_t want1 = budget && RAW_HEAP1_BYTES > budget ? budget : RAW_HEAP1_BYTES;
    uint64_t want2 = budget && RAW_HEAP2_BYTES > budget ? budget : RAW_HEAP2_BYTES;
    CHECK(p->memory_type_count == 4, "%s: memoryTypeCount changed to %u", label, p->memory_type_count);
    for (uint32_t i = 0; i < VK_MAX_MEMORY_TYPES; i++) {
        CHECK(p->memory_types[i].property_flags == 0x10u + i &&
              p->memory_types[i].heap_index == i % 3u,
              "%s: memoryTypes[%u] changed", label, i);
    }
    CHECK(p->memory_heap_count == 3, "%s: memoryHeapCount changed to %u", label, p->memory_heap_count);
    CHECK(p->memory_heaps[0].size == want0 && p->memory_heaps[0].flags == 0x1u,
          "%s: heap[0] got (%llu, 0x%x), want (%llu, 0x1)", label,
          (unsigned long long)p->memory_heaps[0].size, p->memory_heaps[0].flags,
          (unsigned long long)want0);
    CHECK(p->memory_heaps[1].size == want1 && p->memory_heaps[1].flags == 0x3u,
          "%s: heap[1] got (%llu, 0x%x), want (%llu, 0x3)", label,
          (unsigned long long)p->memory_heaps[1].size, p->memory_heaps[1].flags,
          (unsigned long long)want1);
    CHECK(p->memory_heaps[2].size == want2 && p->memory_heaps[2].flags == 0x0u,
          "%s: heap[2] got (%llu, 0x%x), want (%llu, 0x0)", label,
          (unsigned long long)p->memory_heaps[2].size, p->memory_heaps[2].flags,
          (unsigned long long)want2);
    for (uint32_t i = 3; i < VK_MAX_MEMORY_HEAPS; i++) {
        CHECK(p->memory_heaps[i].size == UNUSED_SENTINEL && p->memory_heaps[i].flags == 0x77u,
              "%s: unused heap[%u] was touched", label, i);
    }
}

static void verify_props2_chain(const struct vk_physical_device_memory_properties2 *p2,
                                const struct vk_other_ext *head,
                                const struct vk_memory_budget_properties_ext *mb,
                                const struct vk_other_ext *tail,
                                uint64_t budget, const char *label)
{
    CHECK(p2->type == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_PROPERTIES_2 && p2->next == head,
          "%s: root sType/pNext changed", label);
    verify_props(&p2->memory_properties, budget, label);
    CHECK(head->type == 1000999001 && head->next == (void *)mb &&
          head->payload[0] == UINT64_C(0x1122334455667788) &&
          head->payload[1] == UINT64_C(0x99aabbccddeeff00),
          "%s: preceding pNext node modified", label);
    CHECK(tail->type == 1000999002 && tail->next == NULL &&
          tail->payload[0] == UINT64_C(0xfeedfacecafef00d) &&
          tail->payload[1] == UINT64_C(0x0102030405060708),
          "%s: trailing pNext node modified", label);
    CHECK(mb->type == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT &&
          mb->next == (void *)tail,
          "%s: budget ext sType/pNext modified", label);
    uint64_t b0 = budget && RAW_EXT_BUDGET0 > budget ? budget : RAW_EXT_BUDGET0;
    uint64_t b1 = budget && RAW_EXT_BUDGET1 > budget ? budget : RAW_EXT_BUDGET1;
    uint64_t b2 = budget && RAW_EXT_BUDGET2 > budget ? budget : RAW_EXT_BUDGET2;
    CHECK(mb->heap_budget[0] == b0 && mb->heap_budget[1] == b1 && mb->heap_budget[2] == b2,
          "%s: heapBudget got (%llu, %llu, %llu), want (%llu, %llu, %llu)", label,
          (unsigned long long)mb->heap_budget[0], (unsigned long long)mb->heap_budget[1],
          (unsigned long long)mb->heap_budget[2], (unsigned long long)b0,
          (unsigned long long)b1, (unsigned long long)b2);
    /* heapUsage must never be clamped, even when RAW_EXT_USAGE0 > budget. */
    CHECK(mb->heap_usage[0] == RAW_EXT_USAGE0 &&
          mb->heap_usage[1] == RAW_EXT_USAGE1 &&
          mb->heap_usage[2] == RAW_EXT_USAGE2,
          "%s: heapUsage was modified", label);
    for (uint32_t i = 3; i < VK_MAX_MEMORY_HEAPS; i++) {
        CHECK(mb->heap_budget[i] == UNUSED_SENTINEL &&
              mb->heap_usage[i] == (UNUSED_SENTINEL ^ UINT64_C(0x1111)),
              "%s: unused budget/usage slot %u was modified", label, i);
    }
}

/* ── Mode 1: portable unit test (macOS & Linux) ─────────────────────────── */
#if defined(SHIM_VRAM_PORTABLE_MAIN)

uint64_t couchmix_test_parse_vram_budget(const char *v);
void couchmix_test_clamp_memory_properties(struct vk_physical_device_memory_properties *props,
                                           uint64_t budget);
void couchmix_test_clamp_memory_properties2(struct vk_physical_device_memory_properties2 *props,
                                            uint64_t budget);

int main(void)
{
    errno = EINVAL;
    CHECK(couchmix_test_parse_vram_budget(NULL) == 0, "NULL should disable");
    CHECK(couchmix_test_parse_vram_budget("") == 0, "empty should disable");
    CHECK(couchmix_test_parse_vram_budget("0") == 0, "zero should disable");
    CHECK(couchmix_test_parse_vram_budget("000") == 0, "zeroes should disable");
    CHECK(couchmix_test_parse_vram_budget("-1") == 0, "negative should disable");
    CHECK(couchmix_test_parse_vram_budget("-1415577600") == 0, "negative bytes should disable");
    CHECK(couchmix_test_parse_vram_budget(" -100") == 0, "space+negative should disable");
    CHECK(couchmix_test_parse_vram_budget("+100") == 0, "leading plus should disable");
    CHECK(couchmix_test_parse_vram_budget(" 100") == 0, "leading space should disable");
    CHECK(couchmix_test_parse_vram_budget("100 ") == 0, "trailing space should disable");
    CHECK(couchmix_test_parse_vram_budget("100MiB") == 0, "trailing unit should disable");
    CHECK(couchmix_test_parse_vram_budget("0x400") == 0, "hex prefix should disable");
    CHECK(couchmix_test_parse_vram_budget("abc") == 0, "alpha should disable");
    CHECK(couchmix_test_parse_vram_budget("18446744073709551616") == 0, "overflow should disable");
    CHECK(errno == EINVAL, "parse_vram_budget clobbered errno");

    CHECK(couchmix_test_parse_vram_budget("1") == 1, "1 byte failed");
    CHECK(couchmix_test_parse_vram_budget("1415577600") == TEST_BUDGET_BYTES, "1350 MiB failed");
    CHECK(couchmix_test_parse_vram_budget("18446744073709551615") == UINT64_MAX, "UINT64_MAX failed");
    CHECK(errno == EINVAL, "parse_vram_budget clobbered errno on valid input");

    struct vk_physical_device_memory_properties p;
    populate_raw_props(&p);
    couchmix_test_clamp_memory_properties(&p, 0);
    verify_props(&p, 0, "portable-zero");

    populate_raw_props(&p);
    couchmix_test_clamp_memory_properties(&p, TEST_BUDGET_BYTES);
    verify_props(&p, TEST_BUDGET_BYTES, "portable-1350m");

    populate_raw_props(&p);
    couchmix_test_clamp_memory_properties(&p, UINT64_C(134217728)); /* 128 MiB: clamps all 3 */
    verify_props(&p, UINT64_C(134217728), "portable-128m");

    /* Out-of-range memoryHeapCount from a buggy driver must clamp at 16, never overflow. */
    struct {
        struct vk_physical_device_memory_properties props;
        uint64_t guard_canary;
    } guarded;
    populate_raw_props(&guarded.props);
    guarded.props.memory_heap_count = 99;
    guarded.guard_canary = UNUSED_SENTINEL;
    couchmix_test_clamp_memory_properties(&guarded.props, TEST_BUDGET_BYTES);
    CHECK(guarded.guard_canary == UNUSED_SENTINEL, "out-of-range memoryHeapCount overflowed struct");
    CHECK(guarded.props.memory_heaps[15].size == TEST_BUDGET_BYTES, "heap[15] not clamped when count=99");

    /* VkPhysicalDeviceMemoryProperties2 + VkPhysicalDeviceMemoryBudgetPropertiesEXT + pNext nodes. */
    struct vk_other_ext tail = {
        .type = 1000999002, .next = NULL,
        .payload = {UINT64_C(0xfeedfacecafef00d), UINT64_C(0x0102030405060708)},
    };
    struct vk_memory_budget_properties_ext mb = {
        .type = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT,
        .next = &tail,
    };
    struct vk_other_ext head = {
        .type = 1000999001, .next = &mb,
        .payload = {UINT64_C(0x1122334455667788), UINT64_C(0x99aabbccddeeff00)},
    };
    struct vk_physical_device_memory_properties2 p2 = {
        .type = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_PROPERTIES_2,
        .next = &head,
    };
    populate_raw_props2(&p2);
    couchmix_test_clamp_memory_properties2(&p2, 0);
    verify_props2_chain(&p2, &head, &mb, &tail, 0, "portable-props2-zero");

    populate_raw_props2(&p2);
    couchmix_test_clamp_memory_properties2(&p2, TEST_BUDGET_BYTES);
    verify_props2_chain(&p2, &head, &mb, &tail, TEST_BUDGET_BYTES, "portable-props2-1350m");

    populate_raw_props2(&p2);
    couchmix_test_clamp_memory_properties2(&p2, UINT64_C(104857600)); /* 100 MiB */
    verify_props2_chain(&p2, &head, &mb, &tail, UINT64_C(104857600), "portable-props2-100m");

    couchmix_test_clamp_memory_properties(NULL, TEST_BUDGET_BYTES);
    couchmix_test_clamp_memory_properties2(NULL, TEST_BUDGET_BYTES);

    printf("shim portable vram test: %s\n", fails ? "FAILED" : "ok");
    return !!fails;
}

/* ── Mode 4: Linux LD_PRELOAD end-to-end loader test ────────────────────── */
#else

#include <dlfcn.h>
#include <poll.h>
#include <sys/wait.h>
#include <unistd.h>

#ifdef SHIM_VRAM_TEST_DIRECT
vk_proc vkGetInstanceProcAddr(void *, const char *);
vk_proc vkGetDeviceProcAddr(void *, const char *);
void vkGetPhysicalDeviceMemoryProperties(void *, struct vk_physical_device_memory_properties *);
void vkGetPhysicalDeviceMemoryProperties2(void *, struct vk_physical_device_memory_properties2 *);
int vkQueuePresentKHR(void *, const struct vk_present_info *);
#endif

static void *need(void *lib, const char *name)
{
    void *p = dlsym(lib, name);
    if (!p) {
        fprintf(stderr, "shim_vram_test missing %s: %s\n", name, dlerror());
        exit(2);
    }
    return p;
}

static void run_child_case(const char *loader_path, const char *layer_path, uint64_t expected_budget,
                           int with_heartbeat)
{
    void *layer = dlopen(layer_path, RTLD_NOW | RTLD_LOCAL);
    CHECK(layer != NULL, "dlopen layer failed: %s", dlerror());
    void *(*layer_orig)(unsigned) = need(layer, "stub_layer_vram_export");
    static const char *const layer_names[] = {
        "vkGetInstanceProcAddr",
        "vkGetPhysicalDeviceMemoryProperties",
        "vkGetPhysicalDeviceMemoryProperties2",
        "vkGetPhysicalDeviceMemoryProperties2KHR",
    };
    /* Layer lookups before AND after loader initialization must pass through untouched. */
    for (unsigned i = 0; i < 4; i++) {
        dlerror();
        void *fn = dlsym(layer, layer_names[i]);
        const char *err = dlerror();
        CHECK(fn == layer_orig(i) && err == NULL, "pre-loader layer %s substituted or left dlerror",
              layer_names[i]);
    }

    void *loader = dlopen(loader_path, RTLD_NOW | RTLD_LOCAL);
    CHECK(loader != NULL, "dlopen loader failed: %s", dlerror());

    for (unsigned i = 0; i < 4; i++) {
        dlerror();
        void *fn = dlsym(layer, layer_names[i]);
        const char *err = dlerror();
        CHECK(fn == layer_orig(i) && err == NULL, "post-loader layer %s substituted or left dlerror",
              layer_names[i]);
    }
    vk_resolver layer_gipa = (vk_resolver)layer_orig(0);
    vk_get_mem_props_fn layer_mp =
        (vk_get_mem_props_fn)layer_gipa((void *)0x1, "vkGetPhysicalDeviceMemoryProperties");
    struct vk_physical_device_memory_properties layer_props;
    layer_mp((void *)0x2, &layer_props);
    verify_props(&layer_props, 0, "layer-unclamped");

    void *(*get_inst)(void) = need(loader, "stub_vram_instance");
    void *(*get_phys)(void) = need(loader, "stub_vram_phys_dev");
    void *(*get_dev)(void) = need(loader, "stub_vram_device");
    void *(*get_queue)(void) = need(loader, "stub_vram_queue");
    int *mem_calls = need(loader, "stub_mem_calls");
    int *mem2_calls = need(loader, "stub_mem2_calls");
    int *mem2_khr_calls = need(loader, "stub_mem2_khr_calls");

    void *instance = get_inst(), *phys_dev = get_phys(), *device = get_dev(), *queue = get_queue();
    vk_resolver gipa = need(loader, "vkGetInstanceProcAddr");
    vk_resolver gdpa = need(loader, "vkGetDeviceProcAddr");

    /* NULL instance and device-level queries must stay NULL. */
    CHECK(gipa(NULL, "vkGetPhysicalDeviceMemoryProperties") == NULL &&
          gipa(NULL, "vkGetPhysicalDeviceMemoryProperties2") == NULL &&
          gipa(NULL, "vkGetPhysicalDeviceMemoryProperties2KHR") == NULL,
          "NULL-instance lookup returned non-NULL");
    CHECK(gdpa(device, "vkGetPhysicalDeviceMemoryProperties") == NULL &&
          gdpa(device, "vkGetPhysicalDeviceMemoryProperties2") == NULL &&
          gdpa(device, "vkGetPhysicalDeviceMemoryProperties2KHR") == NULL,
          "device proc lookup fabricated physical-device command");
    /* Hidden KHR symbol is not exported in .dynsym: dlsym on loader must stay NULL. */
    CHECK(dlsym(loader, "vkGetPhysicalDeviceMemoryProperties2KHR") == NULL,
          "dlsym fabricated hidden vkGetPhysicalDeviceMemoryProperties2KHR");

    /* 1. vkGetPhysicalDeviceMemoryProperties via dlsym and vkGetInstanceProcAddr. */
    vk_get_mem_props_fn dlsym_mp = need(loader, "vkGetPhysicalDeviceMemoryProperties");
    vk_get_mem_props_fn gipa_mp =
        (vk_get_mem_props_fn)gipa(instance, "vkGetPhysicalDeviceMemoryProperties");
    CHECK(gipa_mp != NULL, "gipa vkGetPhysicalDeviceMemoryProperties NULL");

    struct vk_physical_device_memory_properties p;
    int before = *mem_calls;
    errno = 0;
    dlsym_mp(phys_dev, &p);
    CHECK(errno == EAGAIN && *mem_calls == before + 1, "dlsym mp call count or errno mismatch");
    verify_props(&p, expected_budget, "dlsym-mp");

    errno = 0;
    gipa_mp(phys_dev, &p);
    CHECK(errno == EAGAIN && *mem_calls == before + 2, "gipa mp call count or errno mismatch");
    verify_props(&p, expected_budget, "gipa-mp");

    /* 2. vkGetPhysicalDeviceMemoryProperties2 via dlsym and vkGetInstanceProcAddr. */
    vk_get_mem_props2_fn dlsym_mp2 = need(loader, "vkGetPhysicalDeviceMemoryProperties2");
    vk_get_mem_props2_fn gipa_mp2 =
        (vk_get_mem_props2_fn)gipa(instance, "vkGetPhysicalDeviceMemoryProperties2");
    vk_get_mem_props2_fn gipa_mp2_khr =
        (vk_get_mem_props2_fn)gipa(instance, "vkGetPhysicalDeviceMemoryProperties2KHR");
    CHECK(gipa_mp2 != NULL && gipa_mp2_khr != NULL, "gipa mp2 / mp2_khr NULL");

    struct vk_other_ext tail = {
        .type = 1000999002, .next = NULL,
        .payload = {UINT64_C(0xfeedfacecafef00d), UINT64_C(0x0102030405060708)},
    };
    struct vk_memory_budget_properties_ext mb = {
        .type = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_BUDGET_PROPERTIES_EXT,
        .next = &tail,
    };
    struct vk_other_ext head = {
        .type = 1000999001, .next = &mb,
        .payload = {UINT64_C(0x1122334455667788), UINT64_C(0x99aabbccddeeff00)},
    };
    struct vk_physical_device_memory_properties2 p2 = {
        .type = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MEMORY_PROPERTIES_2,
        .next = &head,
    };

    int before2 = *mem2_calls;
    errno = 0;
    dlsym_mp2(phys_dev, &p2);
    CHECK(errno == EAGAIN && *mem2_calls == before2 + 1, "dlsym mp2 call count or errno mismatch");
    verify_props2_chain(&p2, &head, &mb, &tail, expected_budget, "dlsym-mp2");

    errno = 0;
    gipa_mp2(phys_dev, &p2);
    CHECK(errno == EAGAIN && *mem2_calls == before2 + 2, "gipa mp2 call count or errno mismatch");
    verify_props2_chain(&p2, &head, &mb, &tail, expected_budget, "gipa-mp2");

    /* 3. vkGetPhysicalDeviceMemoryProperties2KHR (hidden in loader .dynsym, resolved via gipa). */
    int before_khr = *mem2_khr_calls;
    errno = 0;
    gipa_mp2_khr(phys_dev, &p2);
    CHECK(errno == EAGAIN && *mem2_khr_calls == before_khr + 1,
          "gipa mp2_khr call count or errno mismatch");
    verify_props2_chain(&p2, &head, &mb, &tail, expected_budget, "gipa-mp2-khr");

#ifdef SHIM_VRAM_TEST_DIRECT
    /* 4. Direct PLT calls (as Defold links libvulkan.so.1). */
    errno = 0;
    vkGetPhysicalDeviceMemoryProperties(phys_dev, &p);
    CHECK(errno == EAGAIN, "direct mp errno mismatch");
    verify_props(&p, expected_budget, "direct-mp");

    errno = 0;
    vkGetPhysicalDeviceMemoryProperties2(phys_dev, &p2);
    CHECK(errno == EAGAIN, "direct mp2 errno mismatch");
    verify_props2_chain(&p2, &head, &mb, &tail, expected_budget, "direct-mp2");

    vk_get_mem_props2_fn direct_khr = (vk_get_mem_props2_fn)vkGetInstanceProcAddr(
        instance, "vkGetPhysicalDeviceMemoryProperties2KHR");
    CHECK(direct_khr != NULL, "direct gipa mp2_khr NULL");
    direct_khr(phys_dev, &p2);
    verify_props2_chain(&p2, &head, &mb, &tail, expected_budget, "direct-gipa-mp2-khr");
#endif

    if (with_heartbeat) {
        vk_present_fn present = (vk_present_fn)gipa(instance, "vkQueuePresentKHR");
        uint64_t sc = 1;
        uint32_t idx = 0;
        struct vk_present_info pi = {1000001001, NULL, 0, NULL, 1, &sc, &idx, NULL};
        CHECK(present(queue, &pi) == 0, "present failed");
    }
}

static void spawn_and_check(const char *self, const char *loader_path, const char *layer_path,
                            const char *budget_env, uint64_t expected_budget, int with_heartbeat)
{
    int hb[2] = {-1, -1};
    if (pipe(hb) != 0) {
        perror("pipe");
        exit(2);
    }
    pid_t pid = fork();
    if (pid < 0) {
        perror("fork");
        exit(2);
    }
    if (pid == 0) {
        close(hb[0]);
        if (with_heartbeat) {
            char fd_str[32];
            snprintf(fd_str, sizeof fd_str, "%d", hb[1]);
            setenv("COUCHMIX_HEARTBEAT_FD", fd_str, 1);
        } else {
            unsetenv("COUCHMIX_HEARTBEAT_FD");
        }
        unsetenv("COUCHMIX_CONTROL_FD");
        if (budget_env)
            setenv("COUCHMIX_VRAM_BUDGET", budget_env, 1);
        else
            unsetenv("COUCHMIX_VRAM_BUDGET");
        char exp_str[32];
        snprintf(exp_str, sizeof exp_str, "%llu", (unsigned long long)expected_budget);
        setenv("SHIM_VRAM_CHILD_EXPECTED", exp_str, 1);
        setenv("SHIM_VRAM_CHILD_HB", with_heartbeat ? "1" : "0", 1);
        execl(self, self, loader_path, layer_path, (char *)NULL);
        _exit(2);
    }
    close(hb[1]);
    char buf[512];
    size_t total = 0;
    while (total < sizeof buf - 1) {
        ssize_t r = read(hb[0], buf + total, sizeof buf - 1 - total);
        if (r > 0)
            total += (size_t)r;
        else if (r == 0 || errno != EINTR)
            break;
    }
    close(hb[0]);
    buf[total] = '\0';
    int status = 0;
    waitpid(pid, &status, 0);
    CHECK(WIFEXITED(status) && WEXITSTATUS(status) == 0,
          "child failed for budget=%s hb=%d (status=%d)",
          budget_env ? budget_env : "<unset>", with_heartbeat, status);
    if (with_heartbeat) {
        CHECK(total > 0 && strstr(buf, "I 1 ") != NULL && strstr(buf, "\nF 1 ") != NULL,
              "expected I+F heartbeat lines when active, got: %s", buf);
    } else {
        CHECK(total == 0, "standalone COUCHMIX_VRAM_BUDGET emitted unexpected heartbeat bytes");
    }
}

int main(int argc, char **argv)
{
    if (argc != 3)
        return 2;
    const char *expected_env = getenv("SHIM_VRAM_CHILD_EXPECTED");
    if (expected_env) {
        uint64_t expected = (uint64_t)strtoull(expected_env, NULL, 10);
        int with_hb = getenv("SHIM_VRAM_CHILD_HB") && strcmp(getenv("SHIM_VRAM_CHILD_HB"), "1") == 0;
        run_child_case(argv[1], argv[2], expected, with_hb);
        return !!fails;
    }
    /* Parent: fork+exec fresh LD_PRELOAD processes for each budget configuration. */
    spawn_and_check("/proc/self/exe", argv[1], argv[2], NULL, 0, 0);
    spawn_and_check("/proc/self/exe", argv[1], argv[2], "", 0, 0);
    spawn_and_check("/proc/self/exe", argv[1], argv[2], "0", 0, 0);
    spawn_and_check("/proc/self/exe", argv[1], argv[2], "-1", 0, 0);
    spawn_and_check("/proc/self/exe", argv[1], argv[2], " -100", 0, 0);
    spawn_and_check("/proc/self/exe", argv[1], argv[2], "1415577600MiB", 0, 0);
    spawn_and_check("/proc/self/exe", argv[1], argv[2], "18446744073709551616", 0, 0);
    /* Standalone COUCHMIX_VRAM_BUDGET without COUCHMIX_HEARTBEAT_FD. */
    spawn_and_check("/proc/self/exe", argv[1], argv[2], "1415577600", TEST_BUDGET_BYTES, 0);
    /* Combined COUCHMIX_VRAM_BUDGET with active COUCHMIX_HEARTBEAT_FD. */
    spawn_and_check("/proc/self/exe", argv[1], argv[2], "1415577600", TEST_BUDGET_BYTES, 1);
    spawn_and_check("/proc/self/exe", argv[1], argv[2], "104857600", UINT64_C(104857600), 1);

    printf("shim vram preload test (%s): %s\n",
#ifdef SHIM_VRAM_TEST_DIRECT
           "linked",
#else
           "RTLD_LOCAL",
#endif
           fails ? "FAILED" : "ok");
    return !!fails;
}
#endif
#endif
