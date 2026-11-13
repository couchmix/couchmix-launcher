/*
 * couchmix-lsto: the link supervision timeout of a Bluetooth pad's ACL link.
 *
 *   couchmix-lsto [-i hciN] ADDRESS [SLOTS]
 *
 * With SLOTS (0.625 ms each: 8000 is 5 s) it writes the timeout, then reads
 * it back; without, it only reads it. It prints one line of JSON and exits
 * 0 when that worked:
 *
 *   {"ok": true, "address": "E4:17:D8:C5:97:08", "adapter": "hci0", "handle": 12,
 *    "role": "central", "was": 32000, "slots": 8000, "ms": 5000.0}
 *   {"ok": false, "address": ..., "error": "not_connected" | "not_central" | ..., "detail": ...}
 *
 * couchmix-bt runs it for every gamepad that connects (milestone 015): the
 * spec's default, 20 s, is how long a pad that went silent (put into pairing
 * mode, turned off, out of range) stays connected, and with it the pairing
 * screen waited. HCI Write Link Supervision Timeout takes the connection's
 * handle, which only the kernel knows (HCIGETCONNINFO), and the kernel lets
 * a raw HCI socket send it only with CAP_NET_RAW; reading it back needs
 * nothing. couchmix-bt runs as the console user from a user unit, and a user
 * manager can't hand a service a capability (AmbientCapabilities fails with
 * 218/CAPABILITIES), so this small program carries the capability itself:
 * console/pi/setup.sh builds it into /usr/local/libexec, root's and the
 * console user's group's only, with cap_net_raw in its file capabilities.
 * It does this one thing, for a link that's already up.
 *
 * Only the link's central may write it (the HCI spec): on the Pi the pads'
 * links have the Pi as central, as they reconnect (the kernel takes the
 * central role when it accepts them). A link where the pad is central
 * says not_central.
 *
 * The capability is in force only for the one write that needs it: the
 * effective set is cleared first thing, CAP_NET_RAW is raised for the
 * write() of Write Link Supervision Timeout and dropped for good, permitted
 * too, before any of the controller's answer is read. Run as root it keeps
 * nothing else either. Its arguments are checked strictly (an address is
 * exactly AA:BB:CC:DD:EE:FF, an adapter hci0 to hci9999, slots digits only,
 * LSTO_MIN to 65535), it reads no environment and writes no file, and what
 * it prints is rebuilt from what it parsed.
 *
 * No libbluetooth: the few structs and constants are the kernel's
 * (include/net/bluetooth/hci_sock.h), spelled out below.
 */
#include <errno.h>
#include <linux/capability.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#ifndef AF_BLUETOOTH
#define AF_BLUETOOTH 31
#endif
#define BTPROTO_HCI 1
#define SOL_HCI 0
#define HCI_FILTER 2
#define HCI_CHANNEL_RAW 0
#define HCI_COMMAND_PKT 0x01
#define HCI_EVENT_PKT 0x04
#define EVT_CMD_COMPLETE 0x0e
#define EVT_CMD_STATUS 0x0f
#define ACL_LINK 0x01
#define HCI_LM_MASTER 0x0001
#define HCI_MAX_ID 10000 /* the kernel numbers adapters hci0 to hci9999 */
#define HCIGETCONNINFO _IOR('H', 213, int)
/* Host Controller & Baseband (OGF 0x03): Read and Write Link Supervision Timeout. */
#define OP_READ_LSTO 0x0c36
#define OP_WRITE_LSTO 0x0c37
/* What it will write: 1 s to the spec's most, 40.9 s. The spec allows from
 * one slot, but under a second a pad's own stalls would drop it. */
#define LSTO_MIN 1600
#define LSTO_MAX 0xffff

typedef struct {
    uint8_t b[6];
} __attribute__((packed)) bdaddr_t;

struct sockaddr_hci {
    sa_family_t hci_family;
    unsigned short hci_dev;
    unsigned short hci_channel;
};

struct hci_filter {
    uint32_t type_mask;
    uint32_t event_mask[2];
    uint16_t opcode;
};

struct hci_conn_info {
    uint16_t handle;
    bdaddr_t bdaddr;
    uint8_t type;
    uint8_t out;
    uint16_t state;
    uint32_t link_mode;
};

struct hci_conn_info_req {
    bdaddr_t bdaddr;
    uint8_t type;
    struct hci_conn_info conn_info[1];
};

/* What it prints is built from what it parsed, never copied from argv:
 * "?" until the address has parsed. */
static char address[18] = "?";
static char adapter[8] = "hci0";
static int dev = 0;

static void fail(const char *error, const char *detail) {
    printf("{\"ok\": false, \"address\": \"%s\", \"adapter\": \"%s\", \"error\": \"%s\", \"detail\": \"%s\"}\n",
           address, adapter, error, detail ? detail : "");
    exit(1);
}

/* ── the capability: only for the write that needs it ── */
static uint32_t have_raw; /* CAP_NET_RAW's bit, while it's permitted */

static int set_caps(uint32_t permitted, uint32_t effective) {
    struct __user_cap_header_struct h = {_LINUX_CAPABILITY_VERSION_3, 0};
    struct __user_cap_data_struct d[2];
    memset(d, 0, sizeof d);
    d[0].permitted = permitted;
    d[0].effective = effective;
    return (int)syscall(SYS_capset, &h, d);
}

/* First thing: nothing effective, and nothing permitted but CAP_NET_RAW
 * (run as root, everything else goes). Without it nothing changes: the
 * write is refused (not_permitted). */
static void caps_start(void) {
    struct __user_cap_header_struct h = {_LINUX_CAPABILITY_VERSION_3, 0};
    struct __user_cap_data_struct d[2];
    memset(d, 0, sizeof d);
    if (syscall(SYS_capget, &h, d) < 0)
        fail("caps_failed", strerror(errno));
    have_raw = d[0].permitted & (1u << CAP_NET_RAW);
    if (set_caps(have_raw, 0) < 0)
        fail("caps_failed", strerror(errno));
}

static void caps_raise(void) {
    if (have_raw && set_caps(have_raw, have_raw) < 0)
        fail("caps_failed", strerror(errno));
}

static void caps_drop(void) {
    have_raw = 0;
    if (set_caps(0, 0) < 0)
        fail("caps_failed", strerror(errno));
}

/* ── arguments, strictly ── */
static int hexval(char c) {
    if (c >= '0' && c <= '9')
        return c - '0';
    if (c >= 'a' && c <= 'f')
        return c - 'a' + 10;
    if (c >= 'A' && c <= 'F')
        return c - 'A' + 10;
    return -1;
}

/* Exactly AA:BB:CC:DD:EE:FF, either case. */
static int parse_address(const char *s, bdaddr_t *out) {
    if (strlen(s) != 17)
        return -1;
    for (int i = 0; i < 6; i++) {
        int hi = hexval(s[3 * i]), lo = hexval(s[3 * i + 1]);
        if (hi < 0 || lo < 0 || (i < 5 && s[3 * i + 2] != ':'))
            return -1;
        out->b[5 - i] = (uint8_t)(hi << 4 | lo); /* little-endian on the wire */
    }
    snprintf(address, sizeof address, "%02X:%02X:%02X:%02X:%02X:%02X", out->b[5], out->b[4], out->b[3],
             out->b[2], out->b[1], out->b[0]);
    return 0;
}

/* A decimal number of 1 to `digits` digits: no sign, no space, no leading
 * zero. -1 if it isn't one. */
static long parse_number(const char *s, int digits) {
    size_t n = strlen(s);
    if (n < 1 || n > (size_t)digits || strspn(s, "0123456789") != n || (n > 1 && s[0] == '0'))
        return -1;
    return strtol(s, NULL, 10);
}

/* hci0 to hci9999. */
static int parse_adapter(const char *s) {
    long n = strncmp(s, "hci", 3) == 0 ? parse_number(s + 3, 4) : -1;
    if (n < 0 || n >= HCI_MAX_ID)
        return -1;
    dev = (int)n;
    snprintf(adapter, sizeof adapter, "hci%d", dev);
    return 0;
}

/* ── the controller ── */
static double now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
}

/* Send a command and wait for its Command Complete: returns its return
 * parameters' length (status first), at most retmax, copied into ret.
 * Anything malformed is skipped, and so is a success for another handle
 * (Link Supervision Timeout's answers repeat the handle after the status):
 * a raw socket hears every command's answer, not only its own. A
 * privileged command has CAP_NET_RAW for its write() alone. */
static int command(int fd, uint16_t opcode, const uint8_t *params, uint8_t plen, uint8_t *ret, int retmax,
                   int handle, int privileged) {
    uint8_t pkt[4 + 255];
    pkt[0] = HCI_COMMAND_PKT;
    pkt[1] = opcode & 0xff;
    pkt[2] = opcode >> 8;
    pkt[3] = plen;
    memcpy(pkt + 4, params, plen);
    if (privileged)
        caps_raise();
    ssize_t w = write(fd, pkt, 4 + plen);
    int err = errno;
    if (privileged)
        caps_drop();
    if (w != 4 + plen) {
        if (w < 0 && err == EPERM)
            fail("not_permitted", "writing needs CAP_NET_RAW: is the file capability set? (console/pi/setup.sh)");
        fail("write_failed", w < 0 ? strerror(err) : "short write");
    }
    double deadline = now() + 2.0;
    for (;;) {
        int left = (int)((deadline - now()) * 1000);
        if (left <= 0)
            fail("timeout", "no answer from the controller in 2 s");
        struct pollfd p = {fd, POLLIN, 0};
        int r = poll(&p, 1, left);
        if (r < 0 && errno != EINTR)
            fail("read_failed", strerror(errno));
        if (r <= 0)
            continue;
        if (p.revents & (POLLERR | POLLHUP | POLLNVAL)) {
            int so_err = 0;
            socklen_t elen = sizeof so_err;
            if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &so_err, &elen) == 0 && so_err != 0)
                fail("read_failed", strerror(so_err));
            fail("read_failed", "the controller went away");
        }
        uint8_t buf[260];
        ssize_t n = read(fd, buf, sizeof buf);
        if (n < 0) {
            if (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)
                continue;
            fail("read_failed", strerror(errno));
        }
        if (n == 0)
            fail("read_failed", "the controller went away");
        /* An event: its type, its code, and its parameters' length, which
         * has to be what came. */
        if (n < 3 || buf[0] != HCI_EVENT_PKT || buf[2] != n - 3)
            continue;
        if (buf[1] == EVT_CMD_STATUS && n >= 7 && (buf[5] | buf[6] << 8) == opcode && buf[3] != 0) {
            char detail[32];
            snprintf(detail, sizeof detail, "status 0x%02x", buf[3]);
            fail("refused", detail);
        }
        if (buf[1] != EVT_CMD_COMPLETE || n < 7 || (buf[4] | buf[5] << 8) != opcode)
            continue;
        int len = (int)n - 6;
        if (handle >= 0 && len >= 3 && buf[6] == 0 && ((buf[7] | buf[8] << 8) & 0x0fff) != handle)
            continue;
        if (len > retmax)
            len = retmax;
        memcpy(ret, buf + 6, len);
        return len;
    }
}

static int open_adapter(void) {
    int fd = socket(AF_BLUETOOTH, SOCK_RAW | SOCK_CLOEXEC, BTPROTO_HCI);
    if (fd < 0)
        fail("no_bluetooth", strerror(errno));
    struct sockaddr_hci sa = {AF_BLUETOOTH, (unsigned short)dev, HCI_CHANNEL_RAW};
    if (bind(fd, (struct sockaddr *)&sa, sizeof sa) < 0)
        fail("no_adapter", strerror(errno));
    struct hci_filter f;
    memset(&f, 0, sizeof f);
    f.type_mask = 1u << HCI_EVENT_PKT;
    f.event_mask[0] = (1u << EVT_CMD_COMPLETE) | (1u << EVT_CMD_STATUS);
    if (setsockopt(fd, SOL_HCI, HCI_FILTER, &f, sizeof f) < 0)
        fail("filter_failed", strerror(errno));
    return fd;
}

/* --check: whether it may write at all, with no pad needed. It writes the
 * timeout of a handle no link has (0x0eff, the highest there is); the
 * controller answers Unknown Connection Identifier (0x02), which it can
 * only say if the kernel let the command through. Without the capability
 * the kernel refuses it first (not_permitted). */
static int check(void) {
    int fd = open_adapter();
    uint8_t p[4] = {0xff, 0x0e, 0x40, 0x1f};
    uint8_t r[8];
    if (command(fd, OP_WRITE_LSTO, p, 4, r, sizeof r, -1, 1) < 1)
        fail("write_failed", "Write Link Supervision Timeout didn't answer");
    close(fd);
    printf("{\"ok\": true, \"adapter\": \"%s\", \"check\": \"it may write: the controller answered 0x%02x "
           "for a link that isn't there\"}\n", adapter, r[0]);
    return 0;
}

int main(int argc, char **argv) {
    caps_start();
    int arg = 1;
    if (arg + 1 < argc && strcmp(argv[arg], "-i") == 0) {
        if (parse_adapter(argv[arg + 1]) < 0)
            fail("bad_adapter", "an adapter is hci0 to hci9999");
        arg += 2;
    }
    if (arg + 1 == argc && strcmp(argv[arg], "--check") == 0)
        return check();
    if (arg >= argc || argc - arg > 2) {
        fprintf(stderr, "usage: couchmix-lsto [-i hciN] ADDRESS [SLOTS] | [-i hciN] --check\n");
        return 2;
    }
    bdaddr_t ba;
    if (parse_address(argv[arg], &ba) < 0)
        fail("bad_address", "an address is six hex bytes, AA:BB:CC:DD:EE:FF");
    long want = -1;
    if (arg + 1 < argc) {
        want = parse_number(argv[arg + 1], 5);
        if (want < LSTO_MIN || want > LSTO_MAX)
            fail("bad_slots", "slots are 1600 to 65535 (1 s to 40.9 s), 0.625 ms each");
    }
    int fd = open_adapter();
    struct hci_conn_info_req req;
    memset(&req, 0, sizeof req);
    req.bdaddr = ba;
    req.type = ACL_LINK;
    if (ioctl(fd, HCIGETCONNINFO, &req) < 0)
        fail("not_connected", strerror(errno));
    uint16_t handle = req.conn_info[0].handle & 0x0fff;
    const char *role = req.conn_info[0].link_mode & HCI_LM_MASTER ? "central" : "peripheral";

    uint8_t h[2] = {handle & 0xff, handle >> 8};
    uint8_t r[8];
    if (command(fd, OP_READ_LSTO, h, 2, r, sizeof r, handle, 0) < 5 || r[0] != 0)
        fail("read_failed", "Read Link Supervision Timeout didn't answer");
    unsigned was = r[3] | r[4] << 8;
    unsigned slots = was;
    if (want > 0) {
        uint8_t p[4] = {handle & 0xff, handle >> 8, want & 0xff, (want >> 8) & 0xff};
        if (command(fd, OP_WRITE_LSTO, p, 4, r, sizeof r, handle, 1) < 1)
            fail("write_failed", "Write Link Supervision Timeout didn't answer");
        if (r[0] == 0x0c)
            fail(strcmp(role, "central") ? "not_central" : "disallowed",
                 "Command Disallowed: only the link's central may set it");
        if (r[0] != 0) {
            char detail[32];
            snprintf(detail, sizeof detail, "status 0x%02x", r[0]);
            fail("refused", detail);
        }
        if (command(fd, OP_READ_LSTO, h, 2, r, sizeof r, handle, 0) < 5 || r[0] != 0)
            fail("read_failed", "Read Link Supervision Timeout didn't answer after the write");
        slots = r[3] | r[4] << 8;
    }
    close(fd);
    printf("{\"ok\": true, \"address\": \"%s\", \"adapter\": \"%s\", \"handle\": %u, \"role\": \"%s\", "
           "\"was\": %u, \"slots\": %u, \"ms\": %.1f}\n",
           address, adapter, handle, role, was, slots, slots * 0.625);
    return 0;
}
