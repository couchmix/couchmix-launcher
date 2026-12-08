/* Wayland stream proxy for a single game launch. Each display connection gets
 * its own upstream socket and object namespace. Unknown interfaces, including
 * buffer creation and GPU protocols, pass through without decoding. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

enum { CLIENT, SERVER, SIDES };
enum { MAX_CLIENTS = 32, BUCKETS = 257, MAX_OBJECTS = 16384,
       MAX_MESSAGE = 65532, BLOCK_SIZE = 8192, MAX_QUEUE = 4 << 20,
       MAX_RIGHTS = 253 }; /* Linux SCM_MAX_FD per sendmsg */

struct rights {
    unsigned count;
    int fd[MAX_RIGHTS];
};

struct block {
    struct block *next;
    size_t capacity, used, sent, map_offset;
    unsigned nfds;
    int *fds;
    uint8_t data[];
};

struct endpoint {
    int fd;
    bool eof, shutdown;
    struct rights rights;
    size_t buffered, allocated;
    unsigned queued_fds;
    uint8_t input[MAX_MESSAGE];
    struct block *first, *last;
};

enum iface { OTHER, DISPLAY, REGISTRY, COMPOSITOR, SURFACE, WM_BASE,
             XDG_SURFACE, TOPLEVEL };

struct object {
    struct object *next;
    uint32_t id, surface, toplevel;
    enum iface type;
    bool attached;
};

struct connection {
    struct endpoint end[SIDES];
    struct object *objects[BUCKETS];
    unsigned count;
};

static struct connection *clients[MAX_CLIENTS];
static struct sockaddr_un upstream = {.sun_family = AF_UNIX};
static int listener = -1, notify = -1, control = -1;
static volatile sig_atomic_t stopping;
static bool mapped;

static void stop(int sig) { (void)sig; stopping = 1; }

static uint32_t word(const uint8_t *p)
{
    uint32_t value;
    memcpy(&value, p, sizeof(value));
    return value;
}

static int nonblocking(int fd)
{
    int flags = fcntl(fd, F_GETFL);
    return flags == -1 ? -1 : fcntl(fd, F_SETFL, flags | O_NONBLOCK);
}

static struct object *lookup(struct connection *c, uint32_t id)
{
    for (struct object *o = c->objects[id % BUCKETS]; o; o = o->next)
        if (o->id == id) return o;
    return NULL;
}

static struct object *create(struct connection *c, uint32_t id, enum iface type)
{
    if (!id || id >= 0xff000000u || c->count == MAX_OBJECTS || lookup(c, id))
        return NULL;
    struct object *o = calloc(1, sizeof(*o));
    if (o) {
        struct object **slot = &c->objects[id % BUCKETS];
        o->id = id;
        o->type = type;
        o->next = *slot;
        *slot = o;
        c->count++;
    }
    return o;
}

static void forget(struct connection *c, uint32_t id)
{
    struct object **slot = &c->objects[id % BUCKETS];
    while (*slot) {
        struct object *o = *slot;
        if (o->id == id) {
            *slot = o->next;
            c->count--;
            free(o);
            return;
        }
        slot = &o->next;
    }
}

static void close_rights(int *fds, unsigned n)
{
    for (unsigned i = 0; i < n; ++i) close(fds[i]);
}

static void free_block(struct block *b)
{
    close_rights(b->fds, b->nfds);
    free(b->fds);
    free(b);
}

/* FDs are a separate FIFO in Wayland. Attach them to the first forwarded
 * bytes available after receipt (potentially before their consuming message).
 * Start a fresh block for each new ancillary batch to preserve ordering. */
static bool enqueue(struct endpoint *e, const uint8_t *data, size_t size,
                    struct rights *rights, bool map)
{
    unsigned n = rights ? rights->count : 0;
    struct block *b = e->last;
    if (!b || n || b->capacity - b->used < size) {
        size_t capacity = size > BLOCK_SIZE ? size : BLOCK_SIZE;
        b = calloc(1, sizeof(*b) + capacity);
        if (!b) return false;
        if (n) {
            b->fds = malloc(n * sizeof(int));
            if (!b->fds) { free(b); return false; }
            memcpy(b->fds, rights->fd, n * sizeof(int));
            b->nfds = n;
            rights->count = 0;
        }
        b->capacity = capacity;
        if (e->last) e->last->next = b;
        else e->first = b;
        e->last = b;
        e->allocated += capacity;
        e->queued_fds += n;
    }
    memcpy(b->data + b->used, data, size);
    b->used += size;
    if (map && !b->map_offset) b->map_offset = b->used;
    return true;
}

/* One bounded send per poll iteration, so a busy connection cannot starve
 * another. Once the first byte is accepted, the kernel owns a copy of all
 * SCM_RIGHTS, even when the send wrote only a prefix of the block. */
static bool flush(struct endpoint *e)
{
    struct block *b = e->first;
    struct iovec iov = {b->data + b->sent, b->used - b->sent};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(MAX_RIGHTS * sizeof(int))]; } ancillary;
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1};
    if (b->nfds) {
        msg.msg_control = ancillary.bytes;
        msg.msg_controllen = CMSG_SPACE(b->nfds * sizeof(int));
        struct cmsghdr *hdr = CMSG_FIRSTHDR(&msg);
        hdr->cmsg_level = SOL_SOCKET;
        hdr->cmsg_type = SCM_RIGHTS;
        hdr->cmsg_len = CMSG_LEN(b->nfds * sizeof(int));
        memcpy(CMSG_DATA(hdr), b->fds, b->nfds * sizeof(int));
    }
    ssize_t n = sendmsg(e->fd, &msg, MSG_NOSIGNAL);
    if (n <= 0) return n < 0 && (errno == EAGAIN || errno == EINTR);
    e->queued_fds -= b->nfds;
    close_rights(b->fds, b->nfds);
    b->nfds = 0;
    b->sent += (size_t)n;
    if (!mapped && b->map_offset && b->sent >= b->map_offset) {
        ssize_t written;
        do { written = write(notify, "M\n", 2); } while (written < 0 && errno == EINTR);
        if (written != 2) return false;
        mapped = true;
    }
    if (b->sent == b->used) {
        e->allocated -= b->capacity;
        e->first = b->next;
        if (!e->first) e->last = NULL;
        free_block(b);
    }
    return true;
}

/* wl_registry.bind is the sole core request with a dynamic new_id. The name
 * field is already validated by the compositor when it handles the bind. */
static bool bind_object(struct connection *c, const uint8_t *p, size_t size)
{
    if (size < 28) return false;
    uint32_t len = word(p + 12);
    if (len == 0 || len > size - 24 || ((len + 3u) & ~3u) != size - 24 ||
        p[16 + len - 1] != 0 || memchr(p + 16, 0, len - 1))
        return false;
    const char *name = (const char *)(p + 16);
    enum iface type = OTHER;
    if (!strcmp(name, "wl_compositor")) type = COMPOSITOR;
    if (!strcmp(name, "xdg_wm_base")) type = WM_BASE;
    return type == OTHER || create(c, word(p + size - 4), type);
}

static bool message(struct connection *c, int from, uint8_t *p, size_t size)
{
    struct endpoint *to = &c->end[1 - from];
    struct object *o = lookup(c, word(p));
    unsigned op = word(p + 4) & 0xffff;
    enum iface type = o ? o->type : OTHER;
    bool map = false;
    if (from == CLIENT) {
        if (type == DISPLAY && op == 1) {
            if (size != 12 || !create(c, word(p + 8), REGISTRY)) return false;
        } else if (type == REGISTRY && op == 0) {
            if (!bind_object(c, p, size)) return false;
        } else if (type == COMPOSITOR && op == 0) {
            if (size != 12 || !create(c, word(p + 8), SURFACE)) return false;
        } else if (type == WM_BASE && op == 2) {
            if (size != 16) return false;
            struct object *xdg = create(c, word(p + 8), XDG_SURFACE);
            if (!xdg) return false;
            xdg->surface = word(p + 12);
        } else if (type == XDG_SURFACE && op == 1) {
            if (size != 12) return false;
            struct object *top = create(c, word(p + 8), TOPLEVEL);
            struct object *surface = lookup(c, o->surface);
            if (!top || !surface || surface->type != SURFACE) return false;
            surface->toplevel = top->id;
            top->surface = surface->id;
        } else if (type == TOPLEVEL && op == 0) {
            struct object *surface = lookup(c, o->surface);
            if (surface && surface->toplevel == o->id) surface->toplevel = 0;
        } else if (type == SURFACE && op == 1) {
            if (size != 20) return false;
            o->attached = word(p + 8) != 0;
        } else if (type == SURFACE && op == 6) {
            map = !mapped && o->attached && o->toplevel;
            o->attached = false;
        }
    } else if (type == DISPLAY && op == 1) {
        if (size != 12) return false;
        forget(c, word(p + 8));
    }
    return enqueue(to, p, size, &c->end[from].rights, map);
}

static bool receive_messages(struct connection *c, int from)
{
    struct endpoint *e = &c->end[from];
    struct iovec iov = {e->input + e->buffered, sizeof(e->input) - e->buffered};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(MAX_RIGHTS * sizeof(int))]; } ancillary;
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1,
                         .msg_control = ancillary.bytes, .msg_controllen = sizeof(ancillary.bytes)};
    ssize_t n = recvmsg(e->fd, &msg, MSG_CMSG_CLOEXEC);
    if (n < 0) return errno == EAGAIN || errno == EINTR;
    if (!n) {
        e->eof = true;
        return !e->buffered && !e->rights.count;
    }
    bool valid = !(msg.msg_flags & MSG_CTRUNC);
    for (struct cmsghdr *hdr = CMSG_FIRSTHDR(&msg); hdr; hdr = CMSG_NXTHDR(&msg, hdr)) {
        if (hdr->cmsg_type != SCM_RIGHTS || hdr->cmsg_level != SOL_SOCKET) continue;
        size_t count = (hdr->cmsg_len - CMSG_LEN(0)) / sizeof(int);
        if (count > MAX_RIGHTS - e->rights.count) {
            close_rights((int *)CMSG_DATA(hdr), count);
            valid = false;
        } else {
            memcpy(e->rights.fd + e->rights.count, CMSG_DATA(hdr), count * sizeof(int));
            e->rights.count += count;
        }
    }
    if (!valid) return false;
    e->buffered += n;
    size_t pos = 0;
    while (e->buffered - pos >= 8) {
        uint8_t *p = e->input + pos;
        size_t size = word(p + 4) >> 16;
        if (size < 8 || size % 4) return false;
        if (size > e->buffered - pos) break;
        if (!message(c, from, p, size)) return false;
        pos += size;
    }
    e->buffered -= pos;
    memmove(e->input, e->input + pos, e->buffered);
    return true;
}

static void disconnect(unsigned index)
{
    struct connection *c = clients[index];
    for (int side = 0; side < SIDES; side++) {
        struct endpoint *e = &c->end[side];
        close(e->fd);
        close_rights(e->rights.fd, e->rights.count);
        while (e->first) {
            struct block *b = e->first;
            e->first = b->next;
            free_block(b);
        }
    }
    for (unsigned i = 0; i < BUCKETS; i++)
        while (c->objects[i]) forget(c, c->objects[i]->id);
    free(c);
    clients[index] = NULL;
}

static void accept_one(void)
{
    int fd = accept4(listener, NULL, NULL, SOCK_CLOEXEC | SOCK_NONBLOCK);
    if (fd < 0) return;
    unsigned i = 0;
    while (i < MAX_CLIENTS && clients[i]) i++;
    if (i == MAX_CLIENTS) { close(fd); return; }
    int server = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (server < 0 || connect(server, (struct sockaddr *)&upstream, sizeof(upstream)) < 0) {
        perror("wlproxy: upstream");
        if (server >= 0) close(server);
        close(fd);
        return;
    }
    struct connection *c = calloc(1, sizeof(*c));
    if (!c) { close(fd); close(server); return; }
    clients[i] = c;
    c->end[CLIENT].fd = fd;
    c->end[SERVER].fd = server;
    if (!create(c, 1, DISPLAY)) disconnect(i);
}

static bool service(struct connection *c, int side, short events)
{
    struct endpoint *e = &c->end[side];
    if (events & (POLLERR | POLLNVAL)) return false;
    if ((events & POLLOUT) && e->first && !flush(e)) return false;
    if (!e->eof && (events & (POLLIN | POLLHUP)) && !receive_messages(c, side))
        return false;
    return true;
}

static void finish_io(unsigned i)
{
    struct connection *c = clients[i];
    for (int s = 0; s < SIDES; s++) {
        struct endpoint *e = &c->end[s];
        if (c->end[1-s].eof && !e->first && !e->shutdown) {
            shutdown(e->fd, SHUT_WR);
            e->shutdown = true;
        }
    }
    if (c->end[CLIENT].shutdown && c->end[SERVER].shutdown) disconnect(i);
}

static int run(void)
{
    struct pollfd pfds[2 + MAX_CLIENTS * SIDES];
    while (!stopping) {
        pfds[0] = (struct pollfd){.fd = control, .events = POLLIN};
        pfds[1] = (struct pollfd){.fd = listener, .events = POLLIN};
        for (unsigned i = 0; i < MAX_CLIENTS; i++) {
            struct connection *c = clients[i];
            for (int s = 0; s < SIDES; s++) {
                struct pollfd *p = &pfds[2 + i * SIDES + s];
                *p = (struct pollfd){.fd = -1};
                if (!c) continue;
                struct endpoint *e = &c->end[s];
                struct endpoint *dest = &c->end[1-s];
                if (!e->eof && dest->allocated < MAX_QUEUE && dest->queued_fds < MAX_RIGHTS)
                    p->events |= POLLIN;
                if (e->first) p->events |= POLLOUT;
                if (p->events) p->fd = e->fd;
            }
        }
        if (poll(pfds, sizeof(pfds) / sizeof(pfds[0]), -1) < 0) {
            if (errno == EINTR) continue;
            return 1;
        }
        if (pfds[0].revents) {
            char commands[64];
            ssize_t n = read(control, commands, sizeof(commands));
            if (n == 0) break;
            if (n < 0 && errno != EAGAIN && errno != EINTR) return 1;
        }
        for (unsigned i = 0; i < MAX_CLIENTS; i++) {
            for (int s = 0; clients[i] && s < SIDES; s++) {
                if (!service(clients[i], s, pfds[2 + i * SIDES + s].revents)) {
                    disconnect(i);
                    break;
                }
            }
            if (clients[i]) finish_io(i);
        }
        if (pfds[1].revents & POLLIN) accept_one();
    }
    return 0;
}

static int fd_arg(const char *s)
{
    char *end;
    long value = strtol(s, &end, 10);
    return *s && !*end && value >= 0 && value <= INT_MAX ? (int)value : -1;
}

int main(int argc, char **argv)
{
    for (int i = 1; i < argc; i++) {
        const char *arg = argv[i];
        if (++i == argc) return 2;
        if (!strcmp(arg, "--listen-fd")) listener = fd_arg(argv[i]);
        else if (!strcmp(arg, "--notify-fd")) notify = fd_arg(argv[i]);
        else if (!strcmp(arg, "--control-fd")) control = fd_arg(argv[i]);
        else if (!strcmp(arg, "--upstream") && strlen(argv[i]) < sizeof(upstream.sun_path))
            strcpy(upstream.sun_path, argv[i]);
        else return 2;
    }
    if (!upstream.sun_path[0] || nonblocking(listener) || nonblocking(notify) ||
        nonblocking(control)) return 2;
    signal(SIGPIPE, SIG_IGN);
    struct sigaction sa = {.sa_handler = stop};
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    int status = run();
    for (unsigned i = 0; i < MAX_CLIENTS; i++)
        if (clients[i]) disconnect(i);
    return status;
}
