/* A static game fixture. It uses only the Wayland socket, libc and one shm
 * buffer. It deliberately supplies its own app ID and never asks for
 * fullscreen or changes the output's scale. */
#define _GNU_SOURCE
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

enum { DISPLAY = 1, REGISTRY, ROUNDTRIP, COMPOSITOR, WM_BASE, SHM, OUTPUT,
       SURFACE, XDG_SURFACE, TOPLEVEL, POOL, BUFFER };

static int display_fd;
static uint32_t output_w, output_h, scale = 1, width, height;
static int configured, fullscreen, closed, synced;

static void write_bytes(const char *data, size_t length)
{
    while (length) {
        ssize_t n = write(display_fd, data, length);
        assert(n > 0);
        data += n;
        length -= n;
    }
}

static void read_bytes(void *buf, size_t length)
{
    char *data = buf;
    while (length) {
        ssize_t n = read(display_fd, data, length);
        assert(n > 0);
        data += n;
        length -= n;
    }
}

#define REQ(obj, op, ...) do { \
    uint32_t req[] = {obj, 0, __VA_ARGS__}; \
    req[1] = ((uint32_t)sizeof(req) << 16) | (op); \
    write_bytes((const char *)req, sizeof(req)); \
} while (0)

static struct {
    const char *name;
    unsigned global, version;
} interfaces[] = {
    [COMPOSITOR] = {"wl_compositor", 0, 1}, [WM_BASE] = {"xdg_wm_base", 0, 1},
    [SHM] = {"wl_shm", 0, 1}, [OUTPUT] = {"wl_output", 0, 2}
};

static void bind_globals(void)
{
    for (unsigned id = COMPOSITOR; id <= OUTPUT; ++id) {
        assert(interfaces[id].global);
        const char *name = interfaces[id].name;
        size_t len = strlen(name) + 1, padded = (len + 3) / 4;
        uint32_t req[32] = {REGISTRY, (6 + padded) * 4u << 16, interfaces[id].global, len};
        memcpy(req + 4, name, len);
        req[4 + padded] = interfaces[id].version;
        req[5 + padded] = id;
        write_bytes((const char *)req, (6 + padded) * 4);
    }
}

static void dispatch(void)
{
    uint32_t head[2], args[16384];
    read_bytes(head, sizeof(head));
    size_t size = head[1] >> 16;
    unsigned op = head[1] & 0xffff;
    assert(size >= 8 && !(size % 4));
    read_bytes(args, size - 8);
    size_t words = (size - 8)/4;
    if (head[0] == REGISTRY && op == 0) {
        assert(words >= 4 && args[1] && args[1] <= (words - 3) * 4);
        const char *name = (const char *)(args + 2);
        assert(!name[args[1]-1]);
        for (unsigned id = COMPOSITOR; id <= OUTPUT; ++id)
            if (!strcmp(name, interfaces[id].name) && args[words-1] >= interfaces[id].version)
                interfaces[id].global = args[0];
    } else if (head[0] == ROUNDTRIP && op == 0) {
        synced = 1;
    } else if (head[0] == WM_BASE && op == 0) {
        REQ(WM_BASE, 3, args[0]); /* pong */
    } else if (head[0] == OUTPUT && op == 1 && (args[0] & 1)) {
        output_w = args[1];
        output_h = args[2];
    } else if (head[0] == OUTPUT && op == 3) {
        scale = args[0];
    } else if (head[0] == TOPLEVEL && op == 0) {
        width = args[0];
        height = args[1];
        assert(words >= 3 && args[2] / 4 == words - 3);
        fullscreen = 0;
        for (size_t i = 3; i < words; i++)
            if (args[i] == 2) fullscreen = 1; /* xdg_toplevel.state.fullscreen */
    } else if (head[0] == XDG_SURFACE && op == 0) {
        REQ(XDG_SURFACE, 4, args[0]); /* ack_configure */
        configured = 1;
    } else if (head[0] == TOPLEVEL && op == 1) {
        closed = 1;
    } else if (head[0] == DISPLAY && op == 0) {
        fprintf(stderr, "Wayland error on object %u: %s\n", args[0], (const char *)(args + 3));
        exit(2);
    }
}

static void attach_buffer(void)
{
    assert(width && height && width <= 8192 && height <= 8192);
    uint32_t size = width * height * 4;
    int fd = memfd_create("static-game", MFD_CLOEXEC);
    assert(fd >= 0 && !ftruncate(fd, size));
    uint32_t request[] = {SHM, 16u << 16, POOL, size};
    struct iovec iov = {request, sizeof(request)};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(int))]; } control;
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1,
                         .msg_control = &control, .msg_controllen = sizeof(control)};
    struct cmsghdr *hdr = CMSG_FIRSTHDR(&msg);
    hdr->cmsg_level = SOL_SOCKET;
    hdr->cmsg_type = SCM_RIGHTS;
    hdr->cmsg_len = CMSG_LEN(sizeof(int));
    memcpy(CMSG_DATA(hdr), &fd, sizeof(fd));
    ssize_t n = sendmsg(display_fd, &msg, 0);
    assert(n > 0);
    write_bytes((const char *)request+n, sizeof(request)-n);
    close(fd);
    REQ(POOL, 0, BUFFER, 0, width, height, width * 4, 1); /* XRGB8888 */
    REQ(SURFACE, 1, BUFFER, 0, 0);
    REQ(SURFACE, 2, 0, 0, width, height);
    REQ(SURFACE, 6);
}

int main(void)
{
    assert(!getenv("LD_PRELOAD") && access("/run/couchmix/couchmix-shim.so", F_OK) != 0);
    assert(!getenv("COUCHMIX_DEV_TRACE"));
    struct sockaddr_un addr = {.sun_family = AF_UNIX};
    const char *name = getenv("WAYLAND_DISPLAY");
    assert(name);
    int n = name[0] == '/' ? snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", name)
                           : snprintf(addr.sun_path, sizeof(addr.sun_path), "%s/%s", getenv("XDG_RUNTIME_DIR"), name);
    assert(n > 0 && (size_t)n < sizeof(addr.sun_path));
    display_fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    assert(display_fd >= 0 && !connect(display_fd, (struct sockaddr *)&addr, sizeof(addr)));
    REQ(DISPLAY, 1, REGISTRY);
    REQ(DISPLAY, 0, ROUNDTRIP);
    while (!synced) dispatch();
    bind_globals();
    REQ(COMPOSITOR, 0, SURFACE);
    REQ(WM_BASE, 2, XDG_SURFACE, SURFACE);
    REQ(XDG_SURFACE, 1, TOPLEVEL);
    uint32_t app_id[] = {TOPLEVEL, (20u << 16) | 3, 7, 0, 0};
    memcpy(app_id + 3, "mygame", 7);
    write_bytes((const char *)app_id, sizeof(app_id));
    REQ(SURFACE, 6);
    while (!configured) dispatch();
    attach_buffer();
    printf("static: output %ux%u scale %u, window %ux%u fullscreen %d\n",
           output_w, output_h, scale, width, height, fullscreen);
    fflush(stdout);
    while (!closed) dispatch();
    puts("static: received window close");
    close(display_fd);
    return 0;
}
