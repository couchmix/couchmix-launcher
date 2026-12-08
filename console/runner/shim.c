/* Vulkan unified-memory limits and opt-in development crash traces. */
#define _GNU_SOURCE
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>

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

#ifdef COUCHMIX_VRAM_PORTABLE_TEST
EXPORT uint64_t couchmix_test_parse_vram_budget(const char *v)
{
    return parse_vram_budget(v);
}
EXPORT void couchmix_test_clamp_memory_properties(struct vk_physical_device_memory_properties *props,
                                                  uint64_t budget)
{
    vulkan_clamp_memory_properties(props, budget);
}
EXPORT void couchmix_test_clamp_memory_properties2(struct vk_physical_device_memory_properties2 *props,
                                                   uint64_t budget)
{
    vulkan_clamp_memory_properties2(props, budget);
}
#else
#include <dlfcn.h>
#include <fcntl.h>
#include <link.h>
#include <pthread.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <ucontext.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

static uint64_t vram_budget;

static struct { uintptr_t begin, end; } game_text[16];
static int game_text_count;
static uintptr_t game_load_bias;

static int executable_text(struct dl_phdr_info *info, size_t size, void *data)
{
    if (info->dlpi_name && *info->dlpi_name)
        return 0;
    game_load_bias = info->dlpi_addr;
    for (int i = 0; i < info->dlpi_phnum && game_text_count < 16; i++) {
        const ElfW(Phdr) *p = &info->dlpi_phdr[i];
        if (p->p_type != PT_LOAD || !(p->p_flags & PF_X))
            continue;
        game_text[game_text_count].begin = info->dlpi_addr + p->p_vaddr;
        game_text[game_text_count++].end = info->dlpi_addr + p->p_vaddr + p->p_memsz;
    }
    return 1;
}

#if defined(__aarch64__) || defined(__x86_64__)
static int crash_log_fd = -1;
/* Precompute the executable identity before installing the signal handlers.
 * A launcher can exec another ELF inside the same cart. */
static char crash_prefix[2200];
static size_t crash_prefix_len;

/* Collect executable-relative PCs only. Source lookup runs after exit against
 * this launch's ELF, outside the handler and the supervisor's main loop. */
static char *append_game_pc(char *out, uintptr_t pc)
{
    for (int i = 0; i < game_text_count; ++i) {
        if (pc < game_text[i].begin || pc >= game_text[i].end)
            continue;
        uintptr_t offset = pc - game_load_bias;
        *out++ = ' ';
        for (int shift = (int)sizeof(offset) * 8 - 4; shift >= 0; shift -= 4)
            *out++ = "0123456789abcdef"[(offset >> shift) & 15];
        break;
    }
    return out;
}

static void crash_trace(int signum, siginfo_t *info, void *context)
{
    ucontext_t *ctx = context;
#if defined(__aarch64__)
    uintptr_t pc = ctx->uc_mcontext.pc, fp = ctx->uc_mcontext.regs[29], sp = ctx->uc_mcontext.sp;
    uintptr_t lr = ctx->uc_mcontext.regs[30];
#else
    uintptr_t pc = ctx->uc_mcontext.gregs[REG_RIP], fp = ctx->uc_mcontext.gregs[REG_RBP];
    uintptr_t sp = ctx->uc_mcontext.gregs[REG_RSP];
#endif
    char line[sizeof crash_prefix + 512];
    memcpy(line, crash_prefix, crash_prefix_len);
    char *start = line + crash_prefix_len;
    char *end = append_game_pc(start, pc);
#if defined(__aarch64__)
    uintptr_t recorded_lr = 0;
    if (end == start && lr) {
        end = append_game_pc(end, lr - 1);
        if (end > start)
            recorded_lr = lr;
    }
#endif
    /* The kernel validates the source address on write. A corrupt frame or
     * a module without frame pointers ends the walk without another fault. */
    int fds[2];
    if (pipe(fds) == 0) {
        for (int i = 0; i < 24 && fp && fp >= sp && fp - sp < (32u << 20) &&
                                fp % sizeof(uintptr_t) == 0; ++i) {
            uintptr_t frame[2];
            if (write(fds[1], (const void *)fp, sizeof frame) != sizeof frame ||
                read(fds[0], frame, sizeof frame) != sizeof frame)
                break;
            if (frame[1]
#if defined(__aarch64__)
                && !(i == 0 && frame[1] == recorded_lr)
#endif
            )
                end = append_game_pc(end, frame[1] - 1);  /* the calling instruction */
            if (frame[0] <= fp)
                break;
            fp = frame[0];
        }
        close(fds[0]);
        close(fds[1]);
    }
    if (end > start) {
        *end++ = '\n';
        (void)!write(crash_log_fd, line, (size_t)(end - line));
    }
    /* SA_RESETHAND restored the default disposition. Redeliver even for
     * raise(SIGABRT), where returning would otherwise resume the game. */
    raise(signum);
}

static void install_crash_trace(void)
{
    /* The supervisor appends to a regular run log. Keep that descriptor if
     * the game closes stderr or redirects it into a pipe with no reader. */
    struct stat status;
    if (fstat(STDERR_FILENO, &status) < 0 || !S_ISREG(status.st_mode))
        return;
    crash_log_fd = fcntl(STDERR_FILENO, F_DUPFD_CLOEXEC, 3);
    if (crash_log_fd < 0)
        return;
    char executable[1024];
    ssize_t length = readlink("/proc/self/exe", executable, sizeof executable);
    int binary_fd = open("/proc/self/exe", O_RDONLY | O_CLOEXEC);
    if (binary_fd >= 0 && fstat(binary_fd, &status) == 0) {
        crash_prefix_len = snprintf(crash_prefix, sizeof crash_prefix,
                                    "\ncouchmix-executable: %llx %llx ",
                                    (unsigned long long)status.st_dev,
                                    (unsigned long long)status.st_ino);
        if (length > 5 && length < (ssize_t)sizeof executable && !memcmp(executable, "/app/", 5)) {
            for (ssize_t i = 5; i < length; ++i) {
                unsigned char byte = (unsigned char)executable[i];
                crash_prefix[crash_prefix_len++] = "0123456789abcdef"[byte >> 4];
                crash_prefix[crash_prefix_len++] = "0123456789abcdef"[byte & 15];
            }
        }
    }
    if (binary_fd >= 0)
        close(binary_fd);
    static const char marker[] = "\ncouchmix-backtrace:";
    memcpy(crash_prefix + crash_prefix_len, marker, sizeof marker - 1);
    crash_prefix_len += sizeof marker - 1;
    static char emergency_stack[64 * 1024];
    stack_t previous, emergency = {.ss_sp = emergency_stack, .ss_size = sizeof emergency_stack};
    if (sigaltstack(NULL, &previous) == 0 && (previous.ss_flags & SS_DISABLE))
        sigaltstack(&emergency, NULL);
    int fatal[] = {SIGSEGV, SIGBUS, SIGILL, SIGFPE, SIGABRT};
    struct sigaction action = {.sa_sigaction = crash_trace, .sa_flags = SA_SIGINFO | SA_RESETHAND | SA_ONSTACK};
    sigemptyset(&action.sa_mask);
    for (size_t i = 0; i < sizeof fatal / sizeof fatal[0]; ++i) {
        struct sigaction existing;
        if (sigaction(fatal[i], NULL, &existing) == 0 && existing.sa_handler == SIG_DFL)
            sigaction(fatal[i], &action, NULL);
    }
}
#endif

__attribute__((constructor)) static void shim_init(void)
{
    vram_budget = parse_vram_budget(getenv("COUCHMIX_VRAM_BUDGET"));
    const char *trace = getenv("COUCHMIX_DEV_TRACE");
    if (!trace || strcmp(trace, "1") != 0)
        return;
    setvbuf(stdout, NULL, _IOLBF, 0);
#if defined(__aarch64__) || defined(__x86_64__)
    dl_iterate_phdr(executable_text, NULL);
    install_crash_trace();
#endif
}

/* libc's dlsym: by version, since dlsym itself would find this one.
 * (2.34 moved it from libdl into libc; the older versions are its
 * aliases there, and libdl's before.) */
typedef void *(*dlsym_fn)(void *, const char *);
static dlsym_fn libc_dlsym;

static dlsym_fn libc_dlsym_find(void)
{
    static const char *const versions[] = {"GLIBC_2.34", "GLIBC_2.17", "GLIBC_2.2.5", "GLIBC_2.0", NULL};
    for (int i = 0; versions[i]; i++) {
        void *p = dlvsym(RTLD_NEXT, "dlsym", versions[i]);
        if (p)
            return (dlsym_fn)p;
    }
    fprintf(stderr, "couchmix-shim: no dlsym to pass the call on to\n");
    abort();
}

static dlsym_fn get_libc_dlsym(void)
{
    dlsym_fn fn = __atomic_load_n(&libc_dlsym, __ATOMIC_ACQUIRE);
    if (!fn) {
        fn = libc_dlsym_find();
        __atomic_store_n(&libc_dlsym, fn, __ATOMIC_RELEASE);
    }
    return fn;
}

typedef void (*vk_proc)(void);
typedef vk_proc (*vk_get_proc)(void *, const char *);
typedef void (*vk_get_mem_props)(void *, struct vk_physical_device_memory_properties *);
typedef void (*vk_get_mem_props2)(void *, struct vk_physical_device_memory_properties2 *);
EXPORT vk_proc vkGetInstanceProcAddr(void *instance, const char *name);
EXPORT vk_proc vkGetDeviceProcAddr(void *device, const char *name);
EXPORT void vkGetPhysicalDeviceMemoryProperties(void *physical_device,
                                                struct vk_physical_device_memory_properties *props);
EXPORT void vkGetPhysicalDeviceMemoryProperties2(void *physical_device,
                                                 struct vk_physical_device_memory_properties2 *props);
EXPORT void vkGetPhysicalDeviceMemoryProperties2KHR(void *physical_device,
                                                    struct vk_physical_device_memory_properties2 *props);

static struct {
    vk_get_proc instance, device;
    _Atomic(void *) mem_props, mem_props2, mem_props2_khr;
    void *base;
    void *lib; /* retained while the cached functions can be called */
} vk_loader;
static _Atomic int vk_ready;
static pthread_mutex_t vk_mu = PTHREAD_MUTEX_INITIALIZER;

static void *vulkan_optional_export(void *lib, void *base, const char *name, void *self)
{
    void *(*lookup)(void *, const char *) = libc_dlsym_find();
    void *fn = lookup(lib, name);
    if (!fn) {
        dlerror(); /* an optional lookup must not leak its error to dlsym's caller */
        return NULL;
    }
    Dl_info info;
    return fn != self && dladdr(fn, &info) && info.dli_fbase == base ? fn : NULL;
}

static int vulkan_ready(void)
{
    if (atomic_load(&vk_ready))
        return 1;
    /* NOLOAD: a lookup must not load Vulkan into a game that doesn't use
     * it. A failed probe is retryable when the game loads the library.
     * No shim lock is held across dynamic-loader operations. */
    void *lib = dlopen("libvulkan.so.1", RTLD_LAZY | RTLD_NOLOAD);
    if (!lib)
        return 0;
    void *(*lookup)(void *, const char *) = libc_dlsym_find();
    vk_get_proc instance = (vk_get_proc)lookup(lib, "vkGetInstanceProcAddr");
    vk_get_proc device = (vk_get_proc)lookup(lib, "vkGetDeviceProcAddr");
    Dl_info i, d;
    if (!instance || !device || instance == vkGetInstanceProcAddr || device == vkGetDeviceProcAddr ||
        !dladdr((void *)instance, &i) || !dladdr((void *)device, &d) || i.dli_fbase != d.dli_fbase) {
        dlclose(lib);
        return 0;
    }
    void *mem_props = vulkan_optional_export(
        lib, i.dli_fbase, "vkGetPhysicalDeviceMemoryProperties",
        (void *)vkGetPhysicalDeviceMemoryProperties);
    void *mem_props2 = vulkan_optional_export(
        lib, i.dli_fbase, "vkGetPhysicalDeviceMemoryProperties2",
        (void *)vkGetPhysicalDeviceMemoryProperties2);
    void *mem_props2_khr = vulkan_optional_export(
        lib, i.dli_fbase, "vkGetPhysicalDeviceMemoryProperties2KHR",
        (void *)vkGetPhysicalDeviceMemoryProperties2KHR);
    pthread_mutex_lock(&vk_mu);
    if (!atomic_load(&vk_ready)) {
        vk_loader.instance = instance;
        vk_loader.device = device;
        atomic_store(&vk_loader.mem_props, mem_props);
        atomic_store(&vk_loader.mem_props2, mem_props2);
        atomic_store(&vk_loader.mem_props2_khr, mem_props2_khr);
        vk_loader.base = i.dli_fbase;
        vk_loader.lib = lib;
        lib = NULL;
        atomic_store(&vk_ready, 1); /* the complete immutable table */
    }
    pthread_mutex_unlock(&vk_mu);
    if (lib)
        dlclose(lib); /* another caller initialized the same loader */
    return 1;
}

/* Extension trampolines such as vkGetPhysicalDeviceMemoryProperties2KHR
 * have hidden visibility in Khronos libvulkan.so.1 and are surfaced only
 * through vkGetInstanceProcAddr. Cache a loader-owned trampoline the first
 * time an instance resolves it so our wrapper forwards back to the loader. */
static int vulkan_cache_loader_fn(_Atomic(void *) *slot, vk_proc result, void *self)
{
    if (atomic_load(slot))
        return 1;
    Dl_info info;
    if (!result || (void *)result == self || !dladdr((void *)result, &info) ||
        info.dli_fbase != vk_loader.base)
        return 0;
    void *expected = NULL;
    atomic_compare_exchange_strong(slot, &expected, (void *)result);
    return 1;
}

/* Only replace a result the loader actually supplied. Unsupported
 * commands retain NULL, unrelated commands their exact function pointer,
 * and resolver queries remain hooked when an engine builds its tables. */
static vk_proc vulkan_proc(vk_proc result, const char *name, int instance_level)
{
    if (!result)
        return NULL;
    if (strcmp(name, "vkGetInstanceProcAddr") == 0)
        return (vk_proc)vkGetInstanceProcAddr;
    if (strcmp(name, "vkGetDeviceProcAddr") == 0)
        return (vk_proc)vkGetDeviceProcAddr;
    if (instance_level && vram_budget) {
        if (strcmp(name, "vkGetPhysicalDeviceMemoryProperties") == 0) {
            if (vulkan_cache_loader_fn(&vk_loader.mem_props, result,
                                       (void *)vkGetPhysicalDeviceMemoryProperties))
                return (vk_proc)vkGetPhysicalDeviceMemoryProperties;
        } else if (strcmp(name, "vkGetPhysicalDeviceMemoryProperties2") == 0) {
            if (vulkan_cache_loader_fn(&vk_loader.mem_props2, result,
                                       (void *)vkGetPhysicalDeviceMemoryProperties2))
                return (vk_proc)vkGetPhysicalDeviceMemoryProperties2;
        } else if (strcmp(name, "vkGetPhysicalDeviceMemoryProperties2KHR") == 0) {
            if (vulkan_cache_loader_fn(&vk_loader.mem_props2_khr, result,
                                       (void *)vkGetPhysicalDeviceMemoryProperties2KHR))
                return (vk_proc)vkGetPhysicalDeviceMemoryProperties2KHR;
        }
    }
    return result;
}

EXPORT vk_proc vkGetInstanceProcAddr(void *instance, const char *name)
{
    return vulkan_ready() ? vulkan_proc(vk_loader.instance(instance, name), name, 1) : NULL;
}

EXPORT vk_proc vkGetDeviceProcAddr(void *device, const char *name)
{
    return vulkan_ready() ? vulkan_proc(vk_loader.device(device, name), name, 0) : NULL;
}

EXPORT void vkGetPhysicalDeviceMemoryProperties(void *physical_device,
                                                struct vk_physical_device_memory_properties *props)
{
    vk_get_mem_props fn = vulkan_ready() ? (vk_get_mem_props)atomic_load(&vk_loader.mem_props) : NULL;
    if (!fn) {
        fprintf(stderr, "couchmix-shim: no Vulkan loader to pass vkGetPhysicalDeviceMemoryProperties on to\n");
        abort();
    }
    fn(physical_device, props);
    if (vram_budget && props) {
        int saved_errno = errno;
        vulkan_clamp_memory_properties(props, vram_budget);
        errno = saved_errno;
    }
}

EXPORT void vkGetPhysicalDeviceMemoryProperties2(void *physical_device,
                                                 struct vk_physical_device_memory_properties2 *props)
{
    vk_get_mem_props2 fn = vulkan_ready() ? (vk_get_mem_props2)atomic_load(&vk_loader.mem_props2) : NULL;
    if (!fn) {
        fprintf(stderr, "couchmix-shim: no Vulkan loader to pass vkGetPhysicalDeviceMemoryProperties2 on to\n");
        abort();
    }
    fn(physical_device, props);
    if (vram_budget && props) {
        int saved_errno = errno;
        vulkan_clamp_memory_properties2(props, vram_budget);
        errno = saved_errno;
    }
}

EXPORT void vkGetPhysicalDeviceMemoryProperties2KHR(void *physical_device,
                                                    struct vk_physical_device_memory_properties2 *props)
{
    vk_get_mem_props2 fn = vulkan_ready() ? (vk_get_mem_props2)atomic_load(&vk_loader.mem_props2_khr) : NULL;
    if (!fn && atomic_load(&vk_ready))
        fn = (vk_get_mem_props2)atomic_load(&vk_loader.mem_props2);
    if (!fn) {
        fprintf(stderr, "couchmix-shim: no Vulkan loader to pass vkGetPhysicalDeviceMemoryProperties2KHR on to\n");
        abort();
    }
    fn(physical_device, props);
    if (vram_budget && props) {
        int saved_errno = errno;
        vulkan_clamp_memory_properties2(props, vram_budget);
        errno = saved_errno;
    }
}

static void *vulkan_dlsym(void *result, const char *name)
{
    int instance = strcmp(name, "vkGetInstanceProcAddr") == 0;
    int device = strcmp(name, "vkGetDeviceProcAddr") == 0;
    int mem = vram_budget && strcmp(name, "vkGetPhysicalDeviceMemoryProperties") == 0;
    int mem2 = vram_budget && strcmp(name, "vkGetPhysicalDeviceMemoryProperties2") == 0;
    int mem2_khr = vram_budget && strcmp(name, "vkGetPhysicalDeviceMemoryProperties2KHR") == 0;
    if (!instance && !device && !mem && !mem2 && !mem2_khr)
        return result;
    if (!atomic_load(&vk_ready)) {
        /* Do not even probe the loader for a layer's successful lookup:
         * a failed NOLOAD probe would leave a spurious dlerror. Normal
         * system loaders are libvulkan.so[.1] or its versioned target. */
        Dl_info info;
        if (!dladdr(result, &info) || !info.dli_fname)
            return result;
        const char *base = strrchr(info.dli_fname, '/');
        base = base ? base + 1 : info.dli_fname;
        if (strcmp(base, "libvulkan.so") != 0 && strcmp(base, "libvulkan.so.1") != 0 &&
            strncmp(base, "libvulkan.so.1.", 15) != 0)
            return result;
    }
    if (!vulkan_ready())
        return result;
    void *original;
    if (instance)
        original = (void *)vk_loader.instance;
    else if (device)
        original = (void *)vk_loader.device;
    else if (mem)
        original = atomic_load(&vk_loader.mem_props);
    else if (mem2)
        original = atomic_load(&vk_loader.mem_props2);
    else
        original = atomic_load(&vk_loader.mem_props2_khr);
    return result == original ? (void *)vulkan_proc((vk_proc)result, name, 1) : result;
}

EXPORT void *dlsym(void *handle, const char *name)
{
    void *fn = get_libc_dlsym()(handle, name);
    if (!fn || !vram_budget || handle == RTLD_NEXT || handle == RTLD_DEFAULT)
        return fn;
    return vulkan_dlsym(fn, name);
}
#endif
