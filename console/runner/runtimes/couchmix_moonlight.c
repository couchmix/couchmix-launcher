/*
 * couchmix-moonlight: console-owned adapter for Moonlight PC streaming
 * (docs/MILESTONE_023.md).
 *
 * Reads the validated stream identity from /app/payload/stream.json and the
 * supervisor-supplied launch descriptor at /run/couchmix/stream-launch.json,
 * cross-checks app_id (and host_uuid when present), strictly validates the
 * target IPv4 address and stream parameters, sets Wayland/SDL/Qt environment
 * variables while preserving LD_PRELOAD (couchmix-shim.so), and execv()s
 * moonlight-qt with a fixed sanitized argv.
 */

#define _GNU_SOURCE
#include <arpa/inet.h>
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <unistd.h>

#define MAX_JSON_BYTES (16 * 1024)
#define MAX_JSON_DEPTH 16
#define MAX_KEYS 64

static bool copy_bounded(char *dst, size_t dst_cap, const char *src)
{
    size_t len = strlen(src);
    if (len >= dst_cap)
        return false;
    memcpy(dst, src, len + 1);
    return true;
}

static bool has_suffix_ci(const char *s, const char *suf)
{
    size_t sl = strlen(s), fl = strlen(suf);
    if (sl < fl)
        return false;
    return strcasecmp(s + sl - fl, suf) == 0;
}

static bool has_ctrl_chars(const char *s)
{
    for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
        if (*p < 0x20 || *p == 0x7f)
            return true;
    }
    return false;
}

static bool valid_path_common(const char *p)
{
    if (!p || !*p || strlen(p) >= PATH_MAX)
        return false;
    if (has_ctrl_chars(p))
        return false;
    if (strstr(p, "..") != NULL)
        return false;
    return true;
}

static bool valid_payload_path(const char *p, bool allow_test_paths)
{
    if (!valid_path_common(p))
        return false;
    if (!allow_test_paths) {
        if (strncmp(p, "/app/payload/", 13) != 0)
            return false;
    } else if (p[0] != '/') {
        return false;
    }
    return has_suffix_ci(p, ".json");
}

static bool valid_creds_dir(const char *p, bool allow_test_paths)
{
    if (!valid_path_common(p))
        return false;
    if (!allow_test_paths) {
        return strcmp(p, "/run/couchmix/moonlight-creds") == 0 ||
               strncmp(p, "/run/couchmix/", 14) == 0;
    }
    return p[0] == '/';
}

static bool valid_uuid(const char *s)
{
    size_t len = strlen(s);
    if (len == 0 || len > 128)
        return false;
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)s[i];
        if (!(isalnum(c) || c == '-' || c == '_' || c == '.'))
            return false;
    }
    if (strstr(s, "..") != NULL)
        return false;
    return true;
}

static bool valid_ipv4_host(const char *s)
{
    if (!s || !*s || strlen(s) > 15)
        return false;
    for (const char *p = s; *p; p++) {
        if (!((*p >= '0' && *p <= '9') || *p == '.'))
            return false;
    }
    struct in_addr addr;
    if (inet_pton(AF_INET, s, &addr) != 1)
        return false;
    char canonical[INET_ADDRSTRLEN];
    if (!inet_ntop(AF_INET, &addr, canonical, sizeof canonical))
        return false;
    if (strcmp(canonical, s) != 0)
        return false;
    uint32_t ip = ntohl(addr.s_addr);
    uint8_t a = (uint8_t)(ip >> 24);
    uint8_t b = (uint8_t)((ip >> 16) & 0xff);
    /* Reject 0.0.0.0/8, 127.0.0.0/8, 169.254.0.0/16, 224.0.0.0/4, 240.0.0.0/4. */
    if (a == 0 || a == 127 || (a == 169 && b == 254) || a >= 224)
        return false;
    /* Reject pasta gateway (10.0.2.2) and TAP (10.0.2.100). */
    if (ip == 0x0a000202u || ip == 0x0a000264u)
        return false;
    return true;
}

static bool read_regular_file(const char *path, char *buf, size_t max_bytes)
{
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0)
        return false;
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size <= 0 ||
        (size_t)st.st_size > max_bytes) {
        close(fd);
        return false;
    }
    size_t want = (size_t)st.st_size;
    size_t got = 0;
    while (got < want) {
        ssize_t n = read(fd, buf + got, want - got);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0) {
            close(fd);
            return false;
        }
        got += (size_t)n;
    }
    char extra;
    ssize_t tail;
    do {
        tail = read(fd, &extra, 1);
    } while (tail < 0 && errno == EINTR);
    close(fd);
    if (tail != 0)
        return false;
    if (memchr(buf, '\0', got) != NULL)
        return false;
    buf[got] = '\0';
    return true;
}

/* ── Minimal strict JSON parser ────────────────────────────────────────── */

struct json_parser {
    const char *p;
};

enum json_kind {
    J_STRING,
    J_INT,
    J_BOOL,
    J_NULL,
    J_OTHER
};

struct json_val {
    enum json_kind kind;
    char str[257];
    int64_t num;
    bool boolean;
};

static void skip_ws(struct json_parser *jp)
{
    while (*jp->p == ' ' || *jp->p == '\t' || *jp->p == '\r' || *jp->p == '\n')
        jp->p++;
}

static int hex_digit(char c)
{
    if (c >= '0' && c <= '9')
        return c - '0';
    if (c >= 'a' && c <= 'f')
        return 10 + (c - 'a');
    if (c >= 'A' && c <= 'F')
        return 10 + (c - 'A');
    return -1;
}

static bool parse_string(struct json_parser *jp, char *out, size_t cap)
{
    if (*jp->p != '"')
        return false;
    jp->p++;
    size_t n = 0;
    while (*jp->p && *jp->p != '"') {
        unsigned char c = (unsigned char)*jp->p++;
        if (c < 0x20)
            return false;
        if (c == '\\') {
            char esc = *jp->p++;
            unsigned char decoded = 0;
            switch (esc) {
            case '"':
                decoded = '"';
                break;
            case '\\':
                decoded = '\\';
                break;
            case '/':
                decoded = '/';
                break;
            case 'b':
            case 'f':
            case 'n':
            case 'r':
            case 't':
                /* Control characters are forbidden inside Couchmix stream fields. */
                return false;
            case 'u': {
                uint32_t code = 0;
                for (int i = 0; i < 4; i++) {
                    int d = hex_digit(jp->p[i]);
                    if (d < 0)
                        return false;
                    code = (code << 4) | (uint32_t)d;
                }
                jp->p += 4;
                if (code < 0x20 || code == 0x7f || code > 0x7e)
                    return false;
                decoded = (unsigned char)code;
                break;
            }
            default:
                return false;
            }
            if (out) {
                if (n + 1 >= cap)
                    return false;
                out[n++] = (char)decoded;
            }
        } else {
            if (c == 0x7f)
                return false;
            if (out) {
                if (n + 1 >= cap)
                    return false;
                out[n++] = (char)c;
            }
        }
    }
    if (*jp->p != '"')
        return false;
    jp->p++;
    if (out)
        out[n] = '\0';
    return true;
}

static bool skip_value(struct json_parser *jp, int depth);

static bool parse_number(struct json_parser *jp, bool *is_int, int64_t *num_out)
{
    const char *start = jp->p;
    bool neg = false;
    if (*jp->p == '-') {
        neg = true;
        jp->p++;
    }
    if (*jp->p == '0') {
        jp->p++;
        if (*jp->p >= '0' && *jp->p <= '9')
            return false;
    } else if (*jp->p >= '1' && *jp->p <= '9') {
        while (*jp->p >= '0' && *jp->p <= '9')
            jp->p++;
    } else {
        return false;
    }
    bool flt = false;
    if (*jp->p == '.') {
        flt = true;
        jp->p++;
        if (*jp->p < '0' || *jp->p > '9')
            return false;
        while (*jp->p >= '0' && *jp->p <= '9')
            jp->p++;
    }
    if (*jp->p == 'e' || *jp->p == 'E') {
        flt = true;
        jp->p++;
        if (*jp->p == '+' || *jp->p == '-')
            jp->p++;
        if (*jp->p < '0' || *jp->p > '9')
            return false;
        while (*jp->p >= '0' && *jp->p <= '9')
            jp->p++;
    }
    if (is_int)
        *is_int = !flt;
    if (!flt && num_out) {
        errno = 0;
        char *end = NULL;
        long long v = strtoll(start, &end, 10);
        if (errno == ERANGE || end != jp->p)
            return false;
        (void)neg;
        *num_out = (int64_t)v;
    }
    return true;
}

static bool skip_value(struct json_parser *jp, int depth)
{
    if (depth > MAX_JSON_DEPTH)
        return false;
    skip_ws(jp);
    if (*jp->p == '"')
        return parse_string(jp, NULL, 0);
    if (*jp->p == '{') {
        jp->p++;
        skip_ws(jp);
        if (*jp->p == '}') {
            jp->p++;
            return true;
        }
        for (;;) {
            skip_ws(jp);
            if (!parse_string(jp, NULL, 0))
                return false;
            skip_ws(jp);
            if (*jp->p != ':')
                return false;
            jp->p++;
            if (!skip_value(jp, depth + 1))
                return false;
            skip_ws(jp);
            if (*jp->p == ',') {
                jp->p++;
                continue;
            }
            if (*jp->p == '}') {
                jp->p++;
                return true;
            }
            return false;
        }
    }
    if (*jp->p == '[') {
        jp->p++;
        skip_ws(jp);
        if (*jp->p == ']') {
            jp->p++;
            return true;
        }
        for (;;) {
            if (!skip_value(jp, depth + 1))
                return false;
            skip_ws(jp);
            if (*jp->p == ',') {
                jp->p++;
                continue;
            }
            if (*jp->p == ']') {
                jp->p++;
                return true;
            }
            return false;
        }
    }
    if (strncmp(jp->p, "true", 4) == 0) {
        jp->p += 4;
        return true;
    }
    if (strncmp(jp->p, "false", 5) == 0) {
        jp->p += 5;
        return true;
    }
    if (strncmp(jp->p, "null", 4) == 0) {
        jp->p += 4;
        return true;
    }
    if (*jp->p == '-' || (*jp->p >= '0' && *jp->p <= '9'))
        return parse_number(jp, NULL, NULL);
    return false;
}

typedef bool (*field_cb)(const char *key, const struct json_val *val, void *ctx);

static bool parse_object(const char *src, field_cb cb, void *ctx)
{
    struct json_parser jp = {src};
    char seen[MAX_KEYS][65];
    int nseen = 0;

    skip_ws(&jp);
    if (*jp.p != '{')
        return false;
    jp.p++;
    skip_ws(&jp);
    if (*jp.p == '}') {
        jp.p++;
        skip_ws(&jp);
        return *jp.p == '\0';
    }
    for (;;) {
        skip_ws(&jp);
        char key[65];
        if (!parse_string(&jp, key, sizeof key))
            return false;
        for (int i = 0; i < nseen; i++) {
            if (strcmp(seen[i], key) == 0)
                return false; /* duplicate key */
        }
        if (nseen >= MAX_KEYS)
            return false;
        memcpy(seen[nseen++], key, sizeof key);

        skip_ws(&jp);
        if (*jp.p != ':')
            return false;
        jp.p++;
        skip_ws(&jp);

        struct json_val val;
        memset(&val, 0, sizeof val);
        if (*jp.p == '"') {
            val.kind = J_STRING;
            if (!parse_string(&jp, val.str, sizeof val.str))
                return false;
        } else if (strncmp(jp.p, "true", 4) == 0 && !isalnum((unsigned char)jp.p[4]) && jp.p[4] != '_') {
            val.kind = J_BOOL;
            val.boolean = true;
            jp.p += 4;
        } else if (strncmp(jp.p, "false", 5) == 0 && !isalnum((unsigned char)jp.p[5]) && jp.p[5] != '_') {
            val.kind = J_BOOL;
            val.boolean = false;
            jp.p += 5;
        } else if (strncmp(jp.p, "null", 4) == 0 && !isalnum((unsigned char)jp.p[4]) && jp.p[4] != '_') {
            val.kind = J_NULL;
            jp.p += 4;
        } else if (*jp.p == '-' || (*jp.p >= '0' && *jp.p <= '9')) {
            bool is_int = false;
            if (!parse_number(&jp, &is_int, &val.num))
                return false;
            val.kind = is_int ? J_INT : J_OTHER;
        } else if (*jp.p == '{' || *jp.p == '[') {
            val.kind = J_OTHER;
            if (!skip_value(&jp, 1))
                return false;
        } else {
            return false;
        }

        if (!cb(key, &val, ctx))
            return false;

        skip_ws(&jp);
        if (*jp.p == ',') {
            jp.p++;
            continue;
        }
        if (*jp.p == '}') {
            jp.p++;
            break;
        }
        return false;
    }
    skip_ws(&jp);
    return *jp.p == '\0';
}

/* ── Payload (/app/payload/stream.json) ────────────────────────────────── */

struct payload_info {
    bool has_app_id;
    int64_t app_id;
    bool has_host_uuid;
    char host_uuid[129];
};

static bool payload_field(const char *key, const struct json_val *val, void *ctx)
{
    struct payload_info *p = ctx;
    if (strcmp(key, "app_id") == 0) {
        if (val->kind != J_INT || val->num <= 0 || val->num > 4294967295LL)
            return false;
        p->has_app_id = true;
        p->app_id = val->num;
        return true;
    }
    if (strcmp(key, "host_uuid") == 0) {
        if (val->kind != J_STRING || !valid_uuid(val->str))
            return false;
        if (!copy_bounded(p->host_uuid, sizeof p->host_uuid, val->str))
            return false;
        p->has_host_uuid = true;
        return true;
    }
    return true;
}

/* ── Launch descriptor (/run/couchmix/stream-launch.json) ──────────────── */

struct launch_info {
    bool has_host;
    char host[32];
    bool has_app_id;
    int64_t app_id;
    bool has_host_uuid;
    char host_uuid[129];
    char app_name[257];
    int https_port;
    int http_port;
    bool has_width;
    int width;
    bool has_height;
    int height;
    bool has_resolution;
    int res_width;
    int res_height;
    int fps;
    int bitrate_kbps;
    char codec[16];
    char audio_config[16];
    char decoder[16];
    bool stats_overlay;
    char creds_dir[PATH_MAX];
};

static bool parse_resolution_str(const char *s, int *w_out, int *h_out)
{
    if (!s || !*s)
        return false;
    const char *x = strchr(s, 'x');
    if (!x || x == s || x[1] == '\0' || strchr(x + 1, 'x') != NULL)
        return false;
    for (const char *p = s; p < x; p++) {
        if (*p < '0' || *p > '9')
            return false;
    }
    for (const char *p = x + 1; *p; p++) {
        if (*p < '0' || *p > '9')
            return false;
    }
    errno = 0;
    char *end = NULL;
    long w = strtol(s, &end, 10);
    if (errno || end != x || w < 640 || w > 7680)
        return false;
    long h = strtol(x + 1, &end, 10);
    if (errno || *end != '\0' || h < 360 || h > 4320)
        return false;
    *w_out = (int)w;
    *h_out = (int)h;
    return true;
}

static bool launch_field(const char *key, const struct json_val *val, void *ctx)
{
    struct launch_info *l = ctx;
    if (strcmp(key, "host") == 0) {
        if (val->kind != J_STRING || !valid_ipv4_host(val->str))
            return false;
        if (!copy_bounded(l->host, sizeof l->host, val->str))
            return false;
        l->has_host = true;
        return true;
    }
    if (strcmp(key, "app_id") == 0) {
        if (val->kind != J_INT || val->num <= 0 || val->num > 4294967295LL)
            return false;
        l->has_app_id = true;
        l->app_id = val->num;
        return true;
    }
    if (strcmp(key, "host_uuid") == 0) {
        if (val->kind != J_STRING || !valid_uuid(val->str))
            return false;
        if (!copy_bounded(l->host_uuid, sizeof l->host_uuid, val->str))
            return false;
        l->has_host_uuid = true;
        return true;
    }
    if (strcmp(key, "app_name") == 0) {
        if (val->kind == J_NULL)
            return true;
        if (val->kind != J_STRING || has_ctrl_chars(val->str))
            return false;
        if (val->str[0] == '-')
            return false;
        return copy_bounded(l->app_name, sizeof l->app_name, val->str);
    }
    if (strcmp(key, "https_port") == 0) {
        if (val->kind != J_INT || val->num < 1 || val->num > 65535)
            return false;
        l->https_port = (int)val->num;
        return true;
    }
    if (strcmp(key, "http_port") == 0) {
        if (val->kind != J_INT || val->num < 1 || val->num > 65535)
            return false;
        l->http_port = (int)val->num;
        return true;
    }
    if (strcmp(key, "width") == 0) {
        if (val->kind != J_INT || val->num < 640 || val->num > 7680)
            return false;
        l->has_width = true;
        l->width = (int)val->num;
        return true;
    }
    if (strcmp(key, "height") == 0) {
        if (val->kind != J_INT || val->num < 360 || val->num > 4320)
            return false;
        l->has_height = true;
        l->height = (int)val->num;
        return true;
    }
    if (strcmp(key, "resolution") == 0) {
        if (val->kind == J_NULL)
            return true;
        if (val->kind != J_STRING)
            return false;
        if (!parse_resolution_str(val->str, &l->res_width, &l->res_height))
            return false;
        l->has_resolution = true;
        return true;
    }
    if (strcmp(key, "fps") == 0) {
        if (val->kind != J_INT || val->num < 30 || val->num > 240)
            return false;
        l->fps = (int)val->num;
        return true;
    }
    if (strcmp(key, "bitrate_kbps") == 0) {
        if (val->kind != J_INT || val->num < 500 || val->num > 150000)
            return false;
        l->bitrate_kbps = (int)val->num;
        return true;
    }
    if (strcmp(key, "codec") == 0) {
        if (val->kind != J_STRING)
            return false;
        if (strcmp(val->str, "auto") != 0 && strcmp(val->str, "h264") != 0 &&
            strcmp(val->str, "hevc") != 0 && strcmp(val->str, "av1") != 0)
            return false;
        return copy_bounded(l->codec, sizeof l->codec, val->str);
    }
    if (strcmp(key, "audio_config") == 0) {
        if (val->kind != J_STRING)
            return false;
        if (strcmp(val->str, "stereo") != 0 && strcmp(val->str, "5.1") != 0 &&
            strcmp(val->str, "7.1") != 0)
            return false;
        return copy_bounded(l->audio_config, sizeof l->audio_config, val->str);
    }
    if (strcmp(key, "decoder") == 0) {
        if (val->kind == J_NULL)
            return true;
        if (val->kind != J_STRING)
            return false;
        if (strcmp(val->str, "auto") != 0 && strcmp(val->str, "hardware") != 0 &&
            strcmp(val->str, "software") != 0 && strcmp(val->str, "v4l2") != 0 &&
            strcmp(val->str, "rkmpp") != 0 && strcmp(val->str, "sw") != 0)
            return false;
        return copy_bounded(l->decoder, sizeof l->decoder, val->str);
    }
    if (strcmp(key, "stats_overlay") == 0) {
        if (val->kind != J_BOOL)
            return false;
        l->stats_overlay = val->boolean;
        return true;
    }
    if (strcmp(key, "creds_dir") == 0) {
        if (val->kind == J_NULL)
            return true;
        if (val->kind != J_STRING)
            return false;
        return copy_bounded(l->creds_dir, sizeof l->creds_dir, val->str);
    }
    return true;
}

static const char *find_moonlight_bin(bool elevated)
{
    if (!elevated) {
        const char *override = getenv("COUCHMIX_MOONLIGHT_BIN");
        if (override && *override) {
            if (!valid_path_common(override) || override[0] != '/')
                return NULL;
            if (access(override, X_OK) == 0)
                return override;
            return NULL;
        }
    }
    static const char *const CANDIDATES[] = {
        "/usr/lib/couchmix/runtimes/bin/moonlight-qt",
        "/usr/bin/moonlight-qt",
        "/usr/local/bin/moonlight-qt",
        NULL
    };
    for (int i = 0; CANDIDATES[i]; i++) {
        if (access(CANDIDATES[i], X_OK) == 0)
            return CANDIDATES[i];
    }
    return NULL;
}

int main(int argc, char **argv)
{
    bool elevated = (getuid() != geteuid() || getgid() != getegid());
    const char *launch_override = !elevated ? getenv("COUCHMIX_MOONLIGHT_LAUNCH") : NULL;
    bool allow_test_paths = (launch_override && *launch_override);

    if (argc != 2 || !valid_payload_path(argv[1], allow_test_paths)) {
        fprintf(stderr, "usage: couchmix-moonlight /app/payload/stream.json\n");
        return 2;
    }

    const char *launch_path = "/run/couchmix/stream-launch.json";
    if (allow_test_paths) {
        if (!valid_path_common(launch_override) || launch_override[0] != '/' ||
            !has_suffix_ci(launch_override, ".json")) {
            fprintf(stderr, "couchmix-moonlight: invalid launch descriptor path\n");
            return 2;
        }
        launch_path = launch_override;
    }

    char payload_buf[MAX_JSON_BYTES + 1];
    if (!read_regular_file(argv[1], payload_buf, MAX_JSON_BYTES)) {
        fprintf(stderr, "couchmix-moonlight: failed to read payload %s\n", argv[1]);
        return 2;
    }
    struct payload_info payload;
    memset(&payload, 0, sizeof payload);
    if (!parse_object(payload_buf, payload_field, &payload) ||
        !payload.has_app_id || !payload.has_host_uuid) {
        fprintf(stderr, "couchmix-moonlight: invalid payload JSON\n");
        return 2;
    }

    char launch_buf[MAX_JSON_BYTES + 1];
    if (!read_regular_file(launch_path, launch_buf, MAX_JSON_BYTES)) {
        fprintf(stderr, "couchmix-moonlight: failed to read launch descriptor %s\n", launch_path);
        return 2;
    }
    struct launch_info launch;
    memset(&launch, 0, sizeof launch);
    launch.https_port = 47984;
    launch.http_port = 47989;
    launch.width = 1920;
    launch.height = 1080;
    launch.fps = 60;
    launch.bitrate_kbps = 20000;
    snprintf(launch.codec, sizeof launch.codec, "%s", "auto");
    snprintf(launch.audio_config, sizeof launch.audio_config, "%s", "stereo");
    snprintf(launch.decoder, sizeof launch.decoder, "%s", "auto");
    snprintf(launch.creds_dir, sizeof launch.creds_dir, "%s", "/run/couchmix/moonlight-creds");

    if (!parse_object(launch_buf, launch_field, &launch) ||
        !launch.has_host || !launch.has_app_id) {
        fprintf(stderr, "couchmix-moonlight: invalid stream-launch.json\n");
        return 2;
    }
    if (launch.app_id != payload.app_id) {
        fprintf(stderr, "couchmix-moonlight: app_id mismatch between stream.json and stream-launch.json\n");
        return 2;
    }
    if (launch.has_host_uuid && strcmp(launch.host_uuid, payload.host_uuid) != 0) {
        fprintf(stderr, "couchmix-moonlight: host_uuid mismatch\n");
        return 2;
    }
    if (launch.has_width != launch.has_height) {
        fprintf(stderr, "couchmix-moonlight: width and height must both be set\n");
        return 2;
    }
    if (launch.has_resolution) {
        if (launch.has_width && (launch.width != launch.res_width || launch.height != launch.res_height)) {
            fprintf(stderr, "couchmix-moonlight: resolution disagrees with width/height\n");
            return 2;
        }
        launch.width = launch.res_width;
        launch.height = launch.res_height;
    }
    if (!valid_creds_dir(launch.creds_dir, allow_test_paths)) {
        fprintf(stderr, "couchmix-moonlight: invalid creds_dir\n");
        return 2;
    }

    const char *bin = find_moonlight_bin(elevated);
    if (!bin) {
        fprintf(stderr, "couchmix-moonlight: moonlight-qt binary is not installed\n");
        return 127;
    }

    /* Configure Wayland/Qt/SDL while keeping LD_PRELOAD (couchmix-shim.so) intact. */
    setenv("QT_QPA_PLATFORM", "wayland", 1);
    setenv("SDL_VIDEODRIVER", "wayland", 1);
    setenv("SDL_JOYSTICK_HIDAPI", "0", 1);
    setenv("SDL_JOYSTICK_DISABLE_UDEV", "1", 1);
    setenv("SDL_GAMECONTROLLER_USE_BUTTON_LABELS", "0", 1);
    setenv("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1", 1);
    setenv("XDG_CONFIG_HOME", launch.creds_dir, 1);
    setenv("XDG_DATA_HOME", launch.creds_dir, 1);
    setenv("COUCHMIX_MOONLIGHT_CREDS_DIR", launch.creds_dir, 1);
    setenv("HOME", "/tmp", 1);

    char bitrate_arg[32], fps_arg[16], res_arg[32], app_id_arg[32];
    snprintf(bitrate_arg, sizeof bitrate_arg, "%d", launch.bitrate_kbps);
    snprintf(fps_arg, sizeof fps_arg, "%d", launch.fps);
    snprintf(res_arg, sizeof res_arg, "%dx%d", launch.width, launch.height);
    snprintf(app_id_arg, sizeof app_id_arg, "%lld", (long long)launch.app_id);

    const char *decoder_arg = NULL;
    if (strcmp(launch.decoder, "hardware") == 0 ||
        strcmp(launch.decoder, "v4l2") == 0 ||
        strcmp(launch.decoder, "rkmpp") == 0) {
        decoder_arg = "hardware";
    } else if (strcmp(launch.decoder, "software") == 0 ||
               strcmp(launch.decoder, "sw") == 0) {
        decoder_arg = "software";
    }

    char *exec_argv[32];
    int n = 0;
    exec_argv[n++] = (char *)bin;
    exec_argv[n++] = "stream";
    exec_argv[n++] = "--fullscreen";
    exec_argv[n++] = "--video-codec";
    exec_argv[n++] = launch.codec;
    if (decoder_arg) {
        exec_argv[n++] = "--video-decoder";
        exec_argv[n++] = (char *)decoder_arg;
    }
    exec_argv[n++] = "--bitrate";
    exec_argv[n++] = bitrate_arg;
    exec_argv[n++] = "--fps";
    exec_argv[n++] = fps_arg;
    exec_argv[n++] = "--resolution";
    exec_argv[n++] = res_arg;
    exec_argv[n++] = "--audio-config";
    exec_argv[n++] = launch.audio_config;
    exec_argv[n++] = "--no-quit-after";
    if (launch.stats_overlay)
        exec_argv[n++] = "--performance-overlay";
    exec_argv[n++] = launch.host;
    exec_argv[n++] = launch.app_name[0] ? launch.app_name : app_id_arg;
    exec_argv[n] = NULL;

    execv(bin, exec_argv);
    perror("couchmix-moonlight: execv");
    return 126;
}
