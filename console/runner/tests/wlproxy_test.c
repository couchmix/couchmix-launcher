/* Exercise the actual proxy binary with independent Wayland wire endpoints. */
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

#define HEADER(op, nwords) (((uint32_t)(nwords) * 4u << 16) | (op))

static int executable_child, client_listener, server_listener, notify_fd, control_fd;
static char dir[] = "/tmp/couchmix-wlproxy-XXXXXX";
static struct sockaddr_un client_addr = {.sun_family = AF_UNIX};
static struct sockaddr_un server_addr = {.sun_family = AF_UNIX};

static void write_all(int fd, const void *buf, size_t size)
{
    const char *p = buf;
    while (size) {
        ssize_t n = write(fd, p, size);
        assert(n > 0);
        p += n;
        size -= n;
    }
}

static void read_all(int fd, void *buf, size_t size)
{
    char *p = buf;
    while (size) {
        ssize_t n = read(fd, p, size);
        assert(n > 0);
        p += n;
        size -= n;
    }
}

static void expect(int fd, const void *buf, size_t size)
{
    uint8_t observed[65536];
    assert(size <= sizeof(observed));
    read_all(fd, observed, size);
    assert(!memcmp(observed, buf, size));
}

static void send_frame(int src, int dst, const uint32_t *message)
{
    size_t size = message[1] >> 16;
    write_all(src, message, size);
    expect(dst, message, size);
}

#define TRANSMIT(src, dst, ...) send_frame(src, dst, (uint32_t[]){__VA_ARGS__})
#define EMIT(src, ...) do { const uint32_t m[] = {__VA_ARGS__}; write_all(src, m, sizeof(m)); } while (0)

static void quiet(int fd)
{
    struct pollfd p = {.fd = fd, .events = POLLIN};
    assert(poll(&p, 1, 35) == 0);
}

static int make_listener(struct sockaddr_un *addr)
{
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    assert(fd >= 0);
    assert(!bind(fd, (struct sockaddr *)addr, sizeof(*addr)));
    assert(!listen(fd, 16));
    return fd;
}

static void start(const char *proxy)
{
    int notify[2], control[2];
    assert(pipe2(notify, O_CLOEXEC) == 0 && pipe2(control, O_CLOEXEC) == 0);
    client_listener = make_listener(&client_addr);
    server_listener = make_listener(&server_addr);
    pid_t pid = fork();
    assert(pid >= 0);
    if (pid == 0) {
        char l[16], n[16], c[16];
        assert(fcntl(client_listener, F_SETFD, 0) == 0);
        assert(fcntl(notify[1], F_SETFD, 0) == 0);
        assert(fcntl(control[0], F_SETFD, 0) == 0);
        snprintf(l, sizeof(l), "%d", client_listener);
        snprintf(n, sizeof(n), "%d", notify[1]);
        snprintf(c, sizeof(c), "%d", control[0]);
        execl(proxy, proxy, "--listen-fd", l, "--upstream", server_addr.sun_path,
              "--control-fd", c, "--notify-fd", n, (char *)NULL);
        _exit(127);
    }
    executable_child = pid;
    close(client_listener);
    close(notify[1]);
    close(control[0]);
    notify_fd = notify[0];
    control_fd = control[1];
}

static void pair(int *client, int *server)
{
    *client = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    assert(*client >= 0);
    assert(!connect(*client, (struct sockaddr *)&client_addr, sizeof(client_addr)));
    *server = accept4(server_listener, NULL, NULL, SOCK_CLOEXEC);
    assert(*server >= 0);
}

static void stop_proxy(void)
{
    int status;
    close(control_fd);
    assert(waitpid(executable_child, &status, 0) == executable_child);
    assert(WIFEXITED(status) && WEXITSTATUS(status) == 0);
    close(notify_fd);
    close(server_listener);
    assert(!unlink(client_addr.sun_path) && !unlink(server_addr.sun_path));
}

static void send_fd(int socket_fd, const void *bytes, size_t size, int fd)
{
    struct iovec iov = {(void *)bytes, size};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(fd))]; } ancillary;
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1,
                         .msg_control = &ancillary, .msg_controllen = sizeof(ancillary)};
    struct cmsghdr *hdr = CMSG_FIRSTHDR(&msg);
    hdr->cmsg_level = SOL_SOCKET;
    hdr->cmsg_type = SCM_RIGHTS;
    hdr->cmsg_len = CMSG_LEN(sizeof(fd));
    memcpy(CMSG_DATA(hdr), &fd, sizeof(fd));
    assert(sendmsg(socket_fd, &msg, 0) == (ssize_t)size);
}

static void fd_roundtrip(int src, int dst)
{
    int pipefd[2], received;
    const uint32_t message[] = {100, HEADER(9, 3), 0x66666666};
    assert(pipe(pipefd) == 0);
    send_fd(src, message, 3, pipefd[1]);
    close(pipefd[1]);
    quiet(dst); /* the incomplete Wayland header is buffered */
    write_all(src, (const char *)message + 3, sizeof(message) - 3);
    uint32_t actual[3];
    struct iovec iov = {actual, sizeof(actual)};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(int))]; } ancillary;
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1, .msg_control = &ancillary,
                         .msg_controllen = sizeof(ancillary)};
    assert(recvmsg(dst, &msg, MSG_WAITALL) == sizeof(actual));
    assert(!memcmp(actual, message, sizeof(actual)));
    struct cmsghdr *hdr = CMSG_FIRSTHDR(&msg);
    assert(hdr && hdr->cmsg_level == SOL_SOCKET && hdr->cmsg_type == SCM_RIGHTS);
    assert(hdr->cmsg_len == CMSG_LEN(sizeof(received)) && !CMSG_NXTHDR(&msg, hdr));
    memcpy(&received, CMSG_DATA(hdr), sizeof(received));
    write_all(received, "fd", 2);
    close(received);
    expect(pipefd[0], "fd", 2);
    char byte;
    assert(read(pipefd[0], &byte, 1) == 0); /* proxy released its copy */
    close(pipefd[0]);
}

static void bind_global(int client, int server, uint32_t id, const char *name, unsigned version)
{
    uint32_t m[64] = {2, 0, id + 100, strlen(name) + 1};
    unsigned padded = (m[3] + 3) / 4;
    assert(6 + padded <= 64);
    memcpy(&m[4], name, m[3]);
    m[4 + padded] = version;
    m[5 + padded] = id;
    m[1] = HEADER(0, 6 + padded);
    send_frame(client, server, m);
}

static void registry(int client, int server)
{
    TRANSMIT(client, server, 1, HEADER(1, 3), 2);
    bind_global(client, server, 3, "wl_compositor", 6);
    bind_global(client, server, 4, "xdg_wm_base", 6);
}

static void map_test(int client, int server)
{
    registry(client, server);
    TRANSMIT(client, server, 3, HEADER(0, 3), 5);
    TRANSMIT(client, server, 3, HEADER(0, 3), 6);
    TRANSMIT(client, server, 4, HEADER(2, 4), 7, 5);
    TRANSMIT(client, server, 7, HEADER(1, 3), 8);
    TRANSMIT(client, server, 6, HEADER(1, 5), 99, 0, 0);
    TRANSMIT(client, server, 6, HEADER(6, 2)); /* cursor: no toplevel */
    TRANSMIT(client, server, 5, HEADER(6, 2)); /* initial configure */
    TRANSMIT(client, server, 5, HEADER(1, 5), 99, 0, 0);
    TRANSMIT(client, server, 5, HEADER(1, 5), 0, 0, 0);
    TRANSMIT(client, server, 5, HEADER(6, 2)); /* attach replaced by NULL */
    quiet(notify_fd);
    TRANSMIT(client, server, 5, HEADER(1, 5), 99, 0, 0);
    TRANSMIT(client, server, 5, HEADER(6, 2));
    expect(notify_fd, "M\n", 2);
    TRANSMIT(client, server, 5, HEADER(1, 5), 99, 0, 0);
    TRANSMIT(client, server, 5, HEADER(6, 2));
    quiet(notify_fd);
    TRANSMIT(client, server, 8, HEADER(0, 2));
    TRANSMIT(server, client, 1, HEADER(1, 3), 8);
    TRANSMIT(client, server, 7, HEADER(1, 3), 8); /* recycled ID */
}

static void backpressure(int client, int server, int other_client, int other_server)
{
    /* Frames larger than a small send buffer, across enough messages to
     * fill even the proxy's queue. The other connection must keep working. */
    uint32_t frame[16383] = {99, HEADER(2, 16383)};
    int buffer = 4096;
    assert(!setsockopt(client, SOL_SOCKET, SO_SNDBUF, &buffer, sizeof(buffer)));
    pid_t writer = fork();
    assert(writer >= 0);
    if (!writer) {
        for (unsigned i = 0; i < 96; i++) {
            frame[2] = i;
            write_all(client, frame, sizeof(frame));
        }
        _exit(0);
    }
    fd_roundtrip(other_client, other_server);
    for (unsigned i = 0; i < 96; i++) {
        frame[2] = i;
        expect(server, frame, sizeof(frame));
    }
    int status;
    assert(waitpid(writer, &status, 0) == writer && status == 0);
}

int main(int argc, char **argv)
{
    const char *proxy = argc >= 2 ? argv[1] : "./couchmix-wlproxy";
    alarm(30);
    assert(mkdtemp(dir));
    snprintf(client_addr.sun_path, sizeof(client_addr.sun_path), "%s/client", dir);
    snprintf(server_addr.sun_path, sizeof(server_addr.sun_path), "%s/server", dir);
    start(proxy);
    int a, b, x, y;
    pair(&a, &b);
    pair(&x, &y);
    fd_roundtrip(a, b);
    fd_roundtrip(b, a);
    map_test(a, b);
    registry(x, y); /* same IDs refer to different objects on each connection */
    backpressure(a, b, x, y);
    int pipefd[2];
    assert(pipe(pipefd) == 0);
    send_fd(x, "x", 1, pipefd[1]);
    close(pipefd[1]);
    close(x); /* partial header with an FD, then disconnect */
    char byte;
    assert(read(y, &byte, 1) == 0);
    assert(read(pipefd[0], &byte, 1) == 0);
    close(pipefd[0]);
    close(y);
    /* Half-close forwards every last request and still delivers the reply. */
    EMIT(a, 99, HEADER(5, 2));
    assert(!shutdown(a, SHUT_WR));
    expect(b, (uint32_t[]){99, HEADER(5, 2)}, 8);
    assert(read(b, &byte, 1) == 0);
    EMIT(b, 99, HEADER(6, 2));
    close(b);
    expect(a, (uint32_t[]){99, HEADER(6, 2)}, 8);
    assert(read(a, &byte, 1) == 0);
    close(a);
    stop_proxy();
    assert(!rmdir(dir));
    puts("Wayland proxy tests passed");
}
