/* Shader/pipeline cache ownership tests for COUCHMIX_HIDE_SHADER_CACHE=1.
 *
 * Build modes:
 *   1. -DSHIM_SC_STUB_EGL_GL (-shared -Wl,-Bsymbolic-functions): fake EGL +
 *      GLES/GL library advertising EGL_ANDROID_blob_cache,
 *      GL_NUM_PROGRAM_BINARY_FORMATS=2, and GL_{ARB,OES}_get_program_binary.
 *      Its eglGetProcAddress also performs an internal dlsym() lookup to
 *      verify libglvnd-style loaders never recurse with the shim.
 *   2. -DSHIM_SC_STUB_VK_LOADER (-shared -Wl,-soname,libvulkan.so.1
 *      -Wl,-Bsymbolic-functions): fake system Vulkan loader exporting
 *      vkGetPipelineCacheData returning a 24-byte driver blob.
 *   3. -DSHIM_SC_STUB_VK_LAYER (-shared -Wl,-Bsymbolic-functions): fake
 *      Vulkan layer/ICD exporting vkGetPipelineCacheData to verify layer
 *      lookups pass through untouched.
 *   4. Default (RTLD_LOCAL dlopen) and -DSHIM_SC_TEST_DIRECT (linked directly
 *      against libegl-gl-stub.so and libvulkan.so.1): runs under LD_PRELOAD
 *      for active (COUCHMIX_HIDE_SHADER_CACHE=1) and inactive (unset / 0).
 */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define EGL_VENDOR 0x3053
#define EGL_EXTENSIONS 0x3055
#define GL_VERSION 0x1F02
#define GL_EXTENSIONS 0x1F03
#define GL_NUM_EXTENSIONS 0x821D
#define GL_MAX_TEXTURE_SIZE 0x0D33
#define GL_NUM_PROGRAM_BINARY_FORMATS 0x87FE
#define GL_PROGRAM_BINARY_FORMATS 0x87FF

typedef void (*proc_fn)(void);
typedef proc_fn (*egl_get_proc_fn)(const char *);
typedef const char *(*egl_query_string_fn)(void *, int);
typedef void (*egl_set_blob_cache_fn)(void *, const void *, const void *);
typedef unsigned int (*egl_swap_fn)(void *, void *);
typedef void (*gl_get_integerv_fn)(unsigned int, int *);
typedef const unsigned char *(*gl_get_string_fn)(unsigned int);
typedef const unsigned char *(*gl_get_stringi_fn)(unsigned int, unsigned int);
typedef proc_fn (*vk_resolver)(void *, const char *);
typedef int (*vk_get_pipeline_cache_data_fn)(void *, uint64_t, size_t *, void *);

/* ── Mode 1: fake EGL + GLES/GL library ────────────────────────────────── */
#if defined(SHIM_SC_STUB_EGL_GL)

static const char *stub_egl_exts =
    "EGL_KHR_image EGL_ANDROID_blob_cache EGL_ANDROID_blob_cache_v2 EGL_EXT_platform_wayland";
static const char *stub_gl_exts =
    "GL_EXT_debug_marker GL_ARB_get_program_binary GL_ARB_get_program_binary_extra "
    "GL_OES_get_program_binary GL_OES_standard_derivatives";
static const char *const stub_gl_ext_list[] = {
    "GL_EXT_debug_marker",
    "GL_ARB_get_program_binary",
    "GL_ARB_get_program_binary_extra",
    "GL_OES_get_program_binary",
    "GL_OES_standard_derivatives",
};
int stub_blob_cache_calls;
int stub_swaps;
int stub_program_binary_formats_reads;

void stub_set_egl_exts(const char *s) { stub_egl_exts = s; }

unsigned int eglSwapBuffers(void *dpy, void *surface)
{
    (void)dpy;
    (void)surface;
    stub_swaps++;
    return 1;
}

const char *eglQueryString(void *dpy, int name)
{
    (void)dpy;
    if (name == EGL_VENDOR)
        return "Mesa Project";
    if (name == EGL_EXTENSIONS)
        return stub_egl_exts;
    return NULL;
}

void eglSetBlobCacheFuncsANDROID(void *dpy, const void *set, const void *get)
{
    (void)dpy;
    (void)set;
    (void)get;
    stub_blob_cache_calls++;
}

void glGetIntegerv(unsigned int pname, int *data)
{
    if (!data)
        return;
    if (pname == GL_NUM_PROGRAM_BINARY_FORMATS) {
        *data = 2;
    } else if (pname == GL_PROGRAM_BINARY_FORMATS) {
        stub_program_binary_formats_reads++;
        data[0] = 0x1111;
        data[1] = 0x2222;
    } else if (pname == GL_NUM_EXTENSIONS) {
        *data = (int)(sizeof stub_gl_ext_list / sizeof stub_gl_ext_list[0]);
    } else if (pname == GL_MAX_TEXTURE_SIZE) {
        *data = 4096;
    }
}

const unsigned char *glGetString(unsigned int name)
{
    if (name == GL_VERSION)
        return (const unsigned char *)"OpenGL ES 3.2 Mesa";
    if (name == GL_EXTENSIONS)
        return (const unsigned char *)stub_gl_exts;
    return NULL;
}

const unsigned char *glGetStringi(unsigned int name, unsigned int index)
{
    if (name != GL_EXTENSIONS)
        return NULL;
    size_t n = sizeof stub_gl_ext_list / sizeof stub_gl_ext_list[0];
    if (index >= n)
        return NULL;
    return (const unsigned char *)stub_gl_ext_list[index];
}

proc_fn eglGetProcAddress(const char *procname)
{
    if (!procname)
        return NULL;
    if (strcmp(procname, "eglGetProcAddress") == 0)
        return (proc_fn)eglGetProcAddress;
    if (strcmp(procname, "eglSwapBuffers") == 0)
        return (proc_fn)eglSwapBuffers;
    if (strcmp(procname, "eglQueryString") == 0)
        return (proc_fn)eglQueryString;
    if (strcmp(procname, "eglSetBlobCacheFuncsANDROID") == 0)
        return (proc_fn)eglSetBlobCacheFuncsANDROID;
    if (strcmp(procname, "glGetIntegerv") == 0) {
        /* Mimic libglvnd calling dlsym() internally inside eglGetProcAddress:
         * the shim's in_egl_proc guard must let this resolve cleanly without
         * returning the shim wrapper or recursing. */
        Dl_info info;
        if (dladdr((void *)glGetIntegerv, &info) && info.dli_fname) {
            void *self = dlopen(info.dli_fname, RTLD_LAZY | RTLD_NOLOAD);
            if (self) {
                void *p = dlsym(self, "glGetIntegerv");
                dlclose(self);
                if (p)
                    return (proc_fn)p;
            }
        }
        return (proc_fn)glGetIntegerv;
    }
    if (strcmp(procname, "glGetString") == 0)
        return (proc_fn)glGetString;
    if (strcmp(procname, "glGetStringi") == 0)
        return (proc_fn)glGetStringi;
    return NULL;
}

/* ── Mode 2: fake system libvulkan.so.1 ────────────────────────────────── */
#elif defined(SHIM_SC_STUB_VK_LOADER)

static int stub_instance, stub_device, stub_queue;
int stub_vk_pcache_calls;
static const unsigned char stub_pcache_blob[24] = "COUCHMIX-VK-PIPELINE-24";

void *stub_vk_instance(void) { return &stub_instance; }
void *stub_vk_device(void) { return &stub_device; }
void *stub_vk_queue(void) { return &stub_queue; }

int vkQueuePresentKHR(void *queue, const void *info)
{
    (void)queue;
    (void)info;
    return 0;
}

int vkGetPipelineCacheData(void *device, uint64_t cache, size_t *data_size, void *data)
{
    (void)device;
    (void)cache;
    stub_vk_pcache_calls++;
    if (!data_size)
        return 0;
    if (!data) {
        *data_size = sizeof stub_pcache_blob;
        return 0;
    }
    size_t n = *data_size < sizeof stub_pcache_blob ? *data_size : sizeof stub_pcache_blob;
    memcpy(data, stub_pcache_blob, n);
    *data_size = n;
    return 0;
}

proc_fn vkGetDeviceProcAddr(void *device, const char *name)
{
    if (!device || !name)
        return NULL;
    if (strcmp(name, "vkGetDeviceProcAddr") == 0)
        return (proc_fn)vkGetDeviceProcAddr;
    if (strcmp(name, "vkQueuePresentKHR") == 0)
        return (proc_fn)vkQueuePresentKHR;
    if (strcmp(name, "vkGetPipelineCacheData") == 0)
        return (proc_fn)vkGetPipelineCacheData;
    return NULL;
}

proc_fn vkGetInstanceProcAddr(void *instance, const char *name)
{
    if (!name)
        return NULL;
    if (strcmp(name, "vkGetInstanceProcAddr") == 0)
        return (proc_fn)vkGetInstanceProcAddr;
    if (!instance)
        return NULL;
    if (strcmp(name, "vkGetDeviceProcAddr") == 0)
        return (proc_fn)vkGetDeviceProcAddr;
    if (strcmp(name, "vkQueuePresentKHR") == 0)
        return (proc_fn)vkQueuePresentKHR;
    if (strcmp(name, "vkGetPipelineCacheData") == 0)
        return (proc_fn)vkGetPipelineCacheData;
    return NULL;
}

/* ── Mode 3: fake Vulkan layer/ICD ─────────────────────────────────────── */
#elif defined(SHIM_SC_STUB_VK_LAYER)

int stub_layer_pcache_calls;

int vkGetPipelineCacheData(void *device, uint64_t cache, size_t *data_size, void *data)
{
    (void)device;
    (void)cache;
    (void)data;
    stub_layer_pcache_calls++;
    if (data_size)
        *data_size = 77;
    return 73;
}

void *stub_layer_pcache_addr(void) { return (void *)vkGetPipelineCacheData; }

/* ── Mode 4: test runner ───────────────────────────────────────────────── */
#else

#ifdef SHIM_SC_TEST_DIRECT
extern proc_fn eglGetProcAddress(const char *);
extern const char *eglQueryString(void *, int);
extern void eglSetBlobCacheFuncsANDROID(void *, const void *, const void *);
extern void glGetIntegerv(unsigned int, int *);
extern const unsigned char *glGetString(unsigned int);
extern const unsigned char *glGetStringi(unsigned int, unsigned int);
extern proc_fn vkGetInstanceProcAddr(void *, const char *);
extern proc_fn vkGetDeviceProcAddr(void *, const char *);
extern int vkGetPipelineCacheData(void *, uint64_t, size_t *, void *);
#endif

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: ", __LINE__); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

static void *need(void *lib, const char *name)
{
    void *p = dlsym(lib, name);
    if (!p) {
        fprintf(stderr, "shader cache test missing %s: %s\n", name, dlerror());
        exit(2);
    }
    return p;
}

static void check_vk_pcache(vk_get_pipeline_cache_data_fn fn, void *dev, int active,
                            int *driver_calls, const char *via)
{
    int before = *driver_calls;
    size_t sz = 999;
    int rc = fn(dev, 0x42, &sz, NULL);
    CHECK(rc == 0, "%s size query rc=%d", via, rc);
    if (active) {
        CHECK(sz == 0, "%s active size=%zu want 0", via, sz);
        CHECK(*driver_calls == before, "%s active called driver", via);
        unsigned char buf[32];
        memset(buf, 0xAA, sizeof buf);
        sz = sizeof buf;
        rc = fn(dev, 0x42, &sz, buf);
        CHECK(rc == 0 && sz == 0, "%s active data query rc=%d sz=%zu", via, rc, sz);
        CHECK(buf[0] == 0xAA && buf[31] == 0xAA, "%s active mutated caller buffer", via);
        CHECK(*driver_calls == before, "%s active data query called driver", via);
    } else {
        CHECK(sz == 24, "%s inactive size=%zu want 24", via, sz);
        unsigned char buf[32] = {0};
        rc = fn(dev, 0x42, &sz, buf);
        CHECK(rc == 0 && sz == 24 && memcmp(buf, "COUCHMIX-VK-PIPELINE-24", 24) == 0,
              "%s inactive data mismatch (rc=%d sz=%zu)", via, rc, sz);
        CHECK(*driver_calls == before + 2, "%s inactive driver calls=%d", via, *driver_calls - before);
    }
}

int main(int argc, char **argv)
{
    if (argc != 5) {
        fprintf(stderr, "usage: %s <egl-gl-stub> <vk-loader> <vk-layer> <active|inactive>\n", argv[0]);
        return 2;
    }
    int active = strcmp(argv[4], "active") == 0;
    if (!getenv("TEST_SC_REEXEC")) {
        int h[2];
        if (pipe(h))
            return 2;
        char v[32];
        snprintf(v, sizeof v, "%d", h[1]);
        setenv("COUCHMIX_HEARTBEAT_FD", v, 1);
        snprintf(v, sizeof v, "%d", h[0]);
        setenv("TEST_SC_HB_READ", v, 1);
        if (active)
            setenv("COUCHMIX_HIDE_SHADER_CACHE", "1", 1);
        else
            unsetenv("COUCHMIX_HIDE_SHADER_CACHE");
        setenv("TEST_SC_REEXEC", "1", 1);
        execv("/proc/self/exe", argv);
        return 2;
    }
    int hb_r = atoi(getenv("TEST_SC_HB_READ"));

    void *egl = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    void *vk = dlopen(argv[2], RTLD_NOW | RTLD_LOCAL);
    void *layer = dlopen(argv[3], RTLD_NOW | RTLD_LOCAL);
    CHECK(egl && vk && layer, "dlopen failed: %s", dlerror());
    if (!egl || !vk || !layer)
        return 1;

    /* ── EGL + GLES/GL checks ── */
    void (*set_egl_exts)(const char *) = need(egl, "stub_set_egl_exts");
    int *blob_calls = need(egl, "stub_blob_cache_calls");
    int *swaps = need(egl, "stub_swaps");
    int *fmt_reads = need(egl, "stub_program_binary_formats_reads");

    egl_get_proc_fn gpa = need(egl, "eglGetProcAddress");
    egl_query_string_fn qstr_dl = need(egl, "eglQueryString");
    egl_query_string_fn qstr_gpa = (egl_query_string_fn)gpa("eglQueryString");
    CHECK(qstr_gpa != NULL, "eglGetProcAddress(eglQueryString) returned NULL");

    /* Token stripping edge cases for EGL_ANDROID_blob_cache */
    CHECK(strcmp(qstr_dl(NULL, EGL_VENDOR), "Mesa Project") == 0, "EGL_VENDOR changed");
    if (active) {
        const char *got = qstr_dl(NULL, EGL_EXTENSIONS);
        const char *want = "EGL_KHR_image EGL_ANDROID_blob_cache_v2 EGL_EXT_platform_wayland";
        CHECK(got && strcmp(got, want) == 0, "middle strip got=%s", got ? got : "(null)");
        CHECK(strcmp(qstr_gpa(NULL, EGL_EXTENSIONS), want) == 0, "gpa eglQueryString mismatch");

        set_egl_exts("EGL_ANDROID_blob_cache EGL_KHR_fence");
        CHECK(strcmp(qstr_dl(NULL, EGL_EXTENSIONS), "EGL_KHR_fence") == 0, "leading strip failed");

        set_egl_exts("EGL_KHR_fence EGL_ANDROID_blob_cache");
        CHECK(strcmp(qstr_dl(NULL, EGL_EXTENSIONS), "EGL_KHR_fence") == 0, "trailing strip failed");

        set_egl_exts("EGL_ANDROID_blob_cache");
        CHECK(strcmp(qstr_dl(NULL, EGL_EXTENSIONS), "") == 0, "sole token strip failed");

        set_egl_exts("MY_EGL_ANDROID_blob_cache EGL_ANDROID_blob_cache_extra");
        CHECK(strcmp(qstr_dl(NULL, EGL_EXTENSIONS),
                     "MY_EGL_ANDROID_blob_cache EGL_ANDROID_blob_cache_extra") == 0,
              "lookalike tokens were stripped");

        CHECK(gpa("eglSetBlobCacheFuncsANDROID") == NULL,
              "eglGetProcAddress(eglSetBlobCacheFuncsANDROID) not NULL");
        CHECK(dlsym(egl, "eglSetBlobCacheFuncsANDROID") == NULL,
              "dlsym(egl, eglSetBlobCacheFuncsANDROID) not NULL");
        CHECK(dlsym(RTLD_DEFAULT, "eglSetBlobCacheFuncsANDROID") == NULL,
              "dlsym(RTLD_DEFAULT, eglSetBlobCacheFuncsANDROID) not NULL");
    } else {
        const char *got = qstr_dl(NULL, EGL_EXTENSIONS);
        CHECK(got && strstr(got, "EGL_ANDROID_blob_cache ") != NULL,
              "inactive stripped EGL_ANDROID_blob_cache: %s", got ? got : "(null)");
        egl_set_blob_cache_fn set_gpa = (egl_set_blob_cache_fn)gpa("eglSetBlobCacheFuncsANDROID");
        egl_set_blob_cache_fn set_dl = (egl_set_blob_cache_fn)dlsym(egl, "eglSetBlobCacheFuncsANDROID");
        CHECK(set_gpa != NULL && set_dl != NULL, "inactive hid eglSetBlobCacheFuncsANDROID");
        if (set_gpa)
            set_gpa(NULL, NULL, NULL);
        if (set_dl)
            set_dl(NULL, NULL, NULL);
        CHECK(*blob_calls == 2, "inactive blob cache calls=%d want 2", *blob_calls);
    }

    /* eglGetProcAddress("eglSwapBuffers") must still trigger heartbeat. */
    egl_swap_fn swap_gpa = (egl_swap_fn)gpa("eglSwapBuffers");
    CHECK(swap_gpa != NULL && swap_gpa(NULL, NULL) == 1 && *swaps == 1,
          "eglGetProcAddress(eglSwapBuffers) failed");
    char hb[256] = {0};
    ssize_t hn = read(hb_r, hb, sizeof hb - 1);
    CHECK(hn > 0 && strstr(hb, "F 1 ") != NULL, "eglSwapBuffers via eglGetProcAddress missed heartbeat");

    /* GLES/GL checks via both dlsym and eglGetProcAddress (including libglvnd internal dlsym) */
    gl_get_integerv_fn gi_dl = need(egl, "glGetIntegerv");
    gl_get_integerv_fn gi_gpa = (gl_get_integerv_fn)gpa("glGetIntegerv");
    gl_get_string_fn gs_dl = need(egl, "glGetString");
    gl_get_string_fn gs_gpa = (gl_get_string_fn)gpa("glGetString");
    gl_get_stringi_fn gsi_dl = need(egl, "glGetStringi");
    gl_get_stringi_fn gsi_gpa = (gl_get_stringi_fn)gpa("glGetStringi");
    CHECK(gi_gpa && gs_gpa && gsi_gpa, "GL procs missing from eglGetProcAddress");

    int max_tex = 0;
    gi_gpa(GL_MAX_TEXTURE_SIZE, &max_tex);
    CHECK(max_tex == 4096, "unrelated glGetIntegerv changed: %d", max_tex);
    CHECK(strcmp((const char *)gs_gpa(GL_VERSION), "OpenGL ES 3.2 Mesa") == 0, "GL_VERSION changed");

    int num_fmts_dl = -1, num_fmts_gpa = -1;
    gi_dl(GL_NUM_PROGRAM_BINARY_FORMATS, &num_fmts_dl);
    gi_gpa(GL_NUM_PROGRAM_BINARY_FORMATS, &num_fmts_gpa);
    int fmts_buf[2] = {0x5555, 0x6666};
    gi_gpa(GL_PROGRAM_BINARY_FORMATS, fmts_buf);

    int num_exts_dl = -1, num_exts_gpa = -1;
    gi_dl(GL_NUM_EXTENSIONS, &num_exts_dl);
    gi_gpa(GL_NUM_EXTENSIONS, &num_exts_gpa);

    if (active) {
        CHECK(num_fmts_dl == 0 && num_fmts_gpa == 0,
              "active GL_NUM_PROGRAM_BINARY_FORMATS dl=%d gpa=%d want 0", num_fmts_dl, num_fmts_gpa);
        CHECK(*fmt_reads == 0 && fmts_buf[0] == 0x5555 && fmts_buf[1] == 0x6666,
              "active GL_PROGRAM_BINARY_FORMATS touched buffer");
        const char *want_gl =
            "GL_EXT_debug_marker GL_ARB_get_program_binary_extra GL_OES_standard_derivatives";
        CHECK(strcmp((const char *)gs_dl(GL_EXTENSIONS), want_gl) == 0,
              "active glGetString(GL_EXTENSIONS) got=%s", (const char *)gs_dl(GL_EXTENSIONS));
        CHECK(strcmp((const char *)gs_gpa(GL_EXTENSIONS), want_gl) == 0,
              "active gpa glGetString(GL_EXTENSIONS) mismatch");
        CHECK(num_exts_dl == 3 && num_exts_gpa == 3,
              "active GL_NUM_EXTENSIONS dl=%d gpa=%d want 3", num_exts_dl, num_exts_gpa);
        CHECK(strcmp((const char *)gsi_gpa(GL_EXTENSIONS, 0), "GL_EXT_debug_marker") == 0, "ext[0]");
        CHECK(strcmp((const char *)gsi_gpa(GL_EXTENSIONS, 1), "GL_ARB_get_program_binary_extra") == 0, "ext[1]");
        CHECK(strcmp((const char *)gsi_gpa(GL_EXTENSIONS, 2), "GL_OES_standard_derivatives") == 0, "ext[2]");
        CHECK(gsi_gpa(GL_EXTENSIONS, 3) == NULL, "ext[3] out-of-range not NULL");
        CHECK(strcmp((const char *)gsi_dl(GL_EXTENSIONS, 1), "GL_ARB_get_program_binary_extra") == 0, "dl ext[1]");
    } else {
        CHECK(num_fmts_dl == 2 && num_fmts_gpa == 2,
              "inactive GL_NUM_PROGRAM_BINARY_FORMATS dl=%d gpa=%d want 2", num_fmts_dl, num_fmts_gpa);
        CHECK(*fmt_reads == 1 && fmts_buf[0] == 0x1111 && fmts_buf[1] == 0x2222,
              "inactive GL_PROGRAM_BINARY_FORMATS didn't forward");
        CHECK(strstr((const char *)gs_dl(GL_EXTENSIONS), "GL_ARB_get_program_binary ") != NULL &&
              strstr((const char *)gs_dl(GL_EXTENSIONS), "GL_OES_get_program_binary ") != NULL,
              "inactive stripped GL extensions");
        CHECK(num_exts_dl == 5 && num_exts_gpa == 5,
              "inactive GL_NUM_EXTENSIONS dl=%d gpa=%d want 5", num_exts_dl, num_exts_gpa);
        CHECK(strcmp((const char *)gsi_gpa(GL_EXTENSIONS, 1), "GL_ARB_get_program_binary") == 0, "inactive ext[1]");
        CHECK(strcmp((const char *)gsi_gpa(GL_EXTENSIONS, 3), "GL_OES_get_program_binary") == 0, "inactive ext[3]");
    }

#ifdef SHIM_SC_TEST_DIRECT
    /* Direct PLT calls */
    int blob_before = *blob_calls;
    eglSetBlobCacheFuncsANDROID(NULL, NULL, NULL);
    CHECK(*blob_calls == (active ? blob_before : blob_before + 1),
          "direct PLT eglSetBlobCacheFuncsANDROID calls=%d", *blob_calls - blob_before);
    int num_fmts_plt = -1;
    glGetIntegerv(GL_NUM_PROGRAM_BINARY_FORMATS, &num_fmts_plt);
    CHECK(num_fmts_plt == (active ? 0 : 2), "direct PLT GL_NUM_PROGRAM_BINARY_FORMATS=%d", num_fmts_plt);
    if (active) {
        CHECK(strcmp((const char *)glGetStringi(GL_EXTENSIONS, 1), "GL_ARB_get_program_binary_extra") == 0,
              "direct PLT glGetStringi");
    }
#endif

    /* ── Vulkan pipeline cache checks ── */
    void *(*get_inst)(void) = need(vk, "stub_vk_instance");
    void *(*get_dev)(void) = need(vk, "stub_vk_device");
    int *vk_calls = need(vk, "stub_vk_pcache_calls");
    void *inst = get_inst(), *dev = get_dev();

    vk_resolver gipa = need(vk, "vkGetInstanceProcAddr");
    vk_resolver gdpa = need(vk, "vkGetDeviceProcAddr");
    vk_get_pipeline_cache_data_fn pcache_dl = need(vk, "vkGetPipelineCacheData");
    vk_get_pipeline_cache_data_fn pcache_inst = (vk_get_pipeline_cache_data_fn)gipa(inst, "vkGetPipelineCacheData");
    vk_get_pipeline_cache_data_fn pcache_dev = (vk_get_pipeline_cache_data_fn)gdpa(dev, "vkGetPipelineCacheData");
    CHECK(pcache_dl && pcache_inst && pcache_dev, "vkGetPipelineCacheData missing");
    check_vk_pcache(pcache_dl, dev, active, vk_calls, "dlsym");
    check_vk_pcache(pcache_inst, dev, active, vk_calls, "gipa");
    check_vk_pcache(pcache_dev, dev, active, vk_calls, "gdpa");
#ifdef SHIM_SC_TEST_DIRECT
    check_vk_pcache(vkGetPipelineCacheData, dev, active, vk_calls, "direct-plt");
#endif

    /* Layer/ICD vkGetPipelineCacheData must never be substituted. */
    void *(*layer_addr)(void) = need(layer, "stub_layer_pcache_addr");
    int *layer_calls = need(layer, "stub_layer_pcache_calls");
    vk_get_pipeline_cache_data_fn layer_fn = need(layer, "vkGetPipelineCacheData");
    CHECK((void *)layer_fn == layer_addr(), "layer vkGetPipelineCacheData was substituted");
    size_t lsz = 0;
    CHECK(layer_fn(dev, 1, &lsz, NULL) == 73 && lsz == 77 && *layer_calls == 1,
          "layer vkGetPipelineCacheData did not pass through");

    printf("shader cache shim test (%s, %s): %s\n",
#ifdef SHIM_SC_TEST_DIRECT
           "linked",
#else
           "RTLD_LOCAL",
#endif
           active ? "active" : "inactive", fails ? "FAILED" : "ok");
    return !!fails;
}
#endif
