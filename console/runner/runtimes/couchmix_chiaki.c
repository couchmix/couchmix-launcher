/*
 * couchmix-chiaki: console adapter for PlayStation 4 / 5 Remote Play via
 * native ARM64 chiaki / chiaki-ng (docs/MILESTONE_024.md).
 *
 * Validates that the descriptor path is strictly inside /app/payload/ ending
 * in .json (component-by-component O_NOFOLLOW + S_ISREG, rejecting '.' and '..'
 * path segments), reads transient per-launch credentials from
 * /run/chiaki-creds/creds.json (falling back to the payload JSON only when the
 * creds mount is absent, e.g., unit tests), writes resolution/fps/bitrate/codec
 * into a per-launch tmpfs $HOME/.config/Chiaki/Chiaki.conf INI file, and
 * execv()s chiaki-ng or chiaki with real CLI flags (--fullscreen,
 * --exit-app-on-stream-exit for chiaki-ng, --registkey, --morning <base64>,
 * stream <host>). Never logs credentials to stderr and never exports bogus
 * CHIAKI_* env vars or flags.
 */

#define _GNU_SOURCE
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

#ifndef COUCHMIX_PAYLOAD_ROOT
#define COUCHMIX_PAYLOAD_ROOT "/app/payload"
#endif

#ifndef COUCHMIX_CHIAKI_CREDS_DIR
#define COUCHMIX_CHIAKI_CREDS_DIR "/run/chiaki-creds"
#endif

#ifndef COUCHMIX_CHIAKI_HOME_BASE
#define COUCHMIX_CHIAKI_HOME_BASE "/tmp"
#endif

#define PAYLOAD_PREFIX COUCHMIX_PAYLOAD_ROOT "/"
#define PAYLOAD_PREFIX_LEN (sizeof(PAYLOAD_PREFIX) - 1)
#define MAX_JSON_BYTES 16384
#define MAX_JSON_DEPTH 32

struct chiaki_cfg {
    char host[256];
    char host_type[16];
    char resolution[16];
    char codec[16];
    char regist_key[160];
    char rp_key[160];
    int fps;
    int bitrate;
    bool has_host;
    bool has_host_type;
    bool has_resolution;
    bool has_fps;
    bool has_bitrate;
    bool has_codec;
    bool has_regist_key;
    bool has_rp_key;
};

static bool has_suffix_ci(const char *s, const char *suf) {
    size_t sl = strlen(s), fl = strlen(suf);
    if (sl < fl) return false;
    return strcasecmp(s + sl - fl, suf) == 0;
}

static bool valid_rel_inside(const char *rel) {
    if (!rel || !*rel || rel[0] == '/') return false;
    size_t rlen = strlen(rel);
    if (rlen >= PATH_MAX - PAYLOAD_PREFIX_LEN || rel[rlen - 1] == '/') return false;
    if (strchr(rel, '\\') != NULL) return false;
    const char *p = rel;
    while (*p) {
        const char *slash = strchr(p, '/');
        size_t len = slash ? (size_t)(slash - p) : strlen(p);
        if (len == 0 || len > 255) return false;
        if ((len == 1 && p[0] == '.') || (len == 2 && p[0] == '.' && p[1] == '.')) return false;
        for (size_t i = 0; i < len; i++) {
            unsigned char ch = (unsigned char)p[i];
            if (ch < 0x20 || ch == 0x7f) return false;
        }
        if (!slash) break;
        p = slash + 1;
    }
    return true;
}

static bool valid_payload(const char *p) {
    if (!p || strncmp(p, PAYLOAD_PREFIX, PAYLOAD_PREFIX_LEN) != 0) return false;
    if (!valid_rel_inside(p + PAYLOAD_PREFIX_LEN)) return false;
    return has_suffix_ci(p, ".json");
}

/* Open a relative path strictly under COUCHMIX_PAYLOAD_ROOT with O_NOFOLLOW. */
static int open_payload_rel(const char *rel, int *out_err) {
    int dirfd = open(COUCHMIX_PAYLOAD_ROOT, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (dirfd < 0) {
        *out_err = errno;
        return -1;
    }
    char copy[PATH_MAX];
    if (snprintf(copy, sizeof(copy), "%s", rel) >= (int)sizeof(copy)) {
        close(dirfd);
        *out_err = ENAMETOOLONG;
        return -1;
    }
    char *p = copy;
    while (*p) {
        char *slash = strchr(p, '/');
        if (slash) *slash = '\0';
        if (*p == '\0' || strcmp(p, ".") == 0 || strcmp(p, "..") == 0) {
            close(dirfd);
            *out_err = EINVAL;
            return -1;
        }
        if (slash) {
            int next = openat(dirfd, p, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
            int err = errno;
            close(dirfd);
            if (next < 0) {
                *out_err = err;
                return -1;
            }
            dirfd = next;
            p = slash + 1;
        } else {
            int fd = openat(dirfd, p, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
            int err = errno;
            close(dirfd);
            if (fd < 0) {
                *out_err = err;
                return -1;
            }
            struct stat st;
            if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode)) {
                close(fd);
                *out_err = EINVAL;
                return -1;
            }
            *out_err = 0;
            return fd;
        }
    }
    close(dirfd);
    *out_err = EINVAL;
    return -1;
}

static bool read_bounded_json_fd(int fd, char *buf, size_t cap) {
    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size <= 0 || st.st_size > MAX_JSON_BYTES) {
        return false;
    }
    size_t got = 0;
    while (got <= MAX_JSON_BYTES && got + 1 < cap) {
        ssize_t r = read(fd, buf + got, (MAX_JSON_BYTES + 1) - got);
        if (r < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        if (r == 0) break;
        got += (size_t)r;
    }
    if (got == 0 || got > MAX_JSON_BYTES) return false;
    buf[got] = '\0';
    return true;
}

static void skip_ws(const char **pp) {
    const char *p = *pp;
    while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
    *pp = p;
}

static bool read_json_string(const char **pp, char *out, size_t out_sz) {
    const char *p = *pp;
    if (*p != '"') return false;
    p++;
    size_t j = 0;
    while (*p && *p != '"') {
        unsigned char c = (unsigned char)*p++;
        if (c == '\\') {
            if (!*p) return false;
            char esc = *p++;
            switch (esc) {
            case '"':  c = '"'; break;
            case '/':  c = '/'; break;
            case '\\': c = '\\'; break;
            case 'b':  c = '\b'; break;
            case 'f':  c = '\f'; break;
            case 'n':  c = '\n'; break;
            case 'r':  c = '\r'; break;
            case 't':  c = '\t'; break;
            case 'u':
                for (int k = 0; k < 4; k++) {
                    if (!isxdigit((unsigned char)p[k])) return false;
                }
                p += 4;
                c = '?';
                break;
            default:
                return false;
            }
        } else if (c < 0x20) {
            return false;
        }
        if (out) {
            if (j + 1 >= out_sz) return false;
            out[j++] = (char)c;
        }
    }
    if (*p != '"') return false;
    if (out) out[j] = '\0';
    *pp = p + 1;
    return true;
}

static bool read_json_int(const char **pp, long *out) {
    const char *p = *pp;
    bool neg = false;
    if (*p == '-') {
        neg = true;
        p++;
    }
    if (!isdigit((unsigned char)*p)) return false;
    long val = 0;
    if (*p == '0' && isdigit((unsigned char)p[1])) return false;
    while (isdigit((unsigned char)*p)) {
        int d = *p - '0';
        if (val > (LONG_MAX - d) / 10) return false;
        val = val * 10 + d;
        p++;
    }
    if (*p == '.' || *p == 'e' || *p == 'E') return false;
    *out = neg ? -val : val;
    *pp = p;
    return true;
}

static bool skip_json_value(const char **pp, int depth) {
    if (depth > MAX_JSON_DEPTH) return false;
    skip_ws(pp);
    const char *p = *pp;
    if (*p == '"') {
        return read_json_string(pp, NULL, 0);
    }
    if (*p == '{') {
        p++;
        *pp = p;
        skip_ws(pp);
        if (**pp == '}') {
            (*pp)++;
            return true;
        }
        for (;;) {
            skip_ws(pp);
            if (!read_json_string(pp, NULL, 0)) return false;
            skip_ws(pp);
            if (**pp != ':') return false;
            (*pp)++;
            if (!skip_json_value(pp, depth + 1)) return false;
            skip_ws(pp);
            if (**pp == ',') {
                (*pp)++;
                continue;
            }
            if (**pp == '}') {
                (*pp)++;
                return true;
            }
            return false;
        }
    }
    if (*p == '[') {
        p++;
        *pp = p;
        skip_ws(pp);
        if (**pp == ']') {
            (*pp)++;
            return true;
        }
        for (;;) {
            if (!skip_json_value(pp, depth + 1)) return false;
            skip_ws(pp);
            if (**pp == ',') {
                (*pp)++;
                continue;
            }
            if (**pp == ']') {
                (*pp)++;
                return true;
            }
            return false;
        }
    }
    if (strncmp(p, "true", 4) == 0) { *pp = p + 4; return true; }
    if (strncmp(p, "false", 5) == 0) { *pp = p + 5; return true; }
    if (strncmp(p, "null", 4) == 0) { *pp = p + 4; return true; }
    if (*p == '-' || isdigit((unsigned char)*p)) {
        if (*p == '-') p++;
        if (!isdigit((unsigned char)*p)) return false;
        while (isdigit((unsigned char)*p)) p++;
        if (*p == '.') {
            p++;
            if (!isdigit((unsigned char)*p)) return false;
            while (isdigit((unsigned char)*p)) p++;
        }
        if (*p == 'e' || *p == 'E') {
            p++;
            if (*p == '+' || *p == '-') p++;
            if (!isdigit((unsigned char)*p)) return false;
            while (isdigit((unsigned char)*p)) p++;
        }
        *pp = p;
        return true;
    }
    return false;
}

static bool parse_chiaki_json_overlay(const char *json, struct chiaki_cfg *cfg) {
    const char *p = json;
    skip_ws(&p);
    if (*p != '{') return false;
    p++;
    skip_ws(&p);
    if (*p == '}') {
        p++;
        skip_ws(&p);
        return *p == '\0';
    }
    for (;;) {
        skip_ws(&p);
        char key[64];
        const char *saved = p;
        bool known_len = read_json_string(&p, key, sizeof(key));
        if (!known_len) {
            p = saved;
            if (!read_json_string(&p, NULL, 0)) return false;
            key[0] = '\0';
        }
        skip_ws(&p);
        if (*p != ':') return false;
        p++;
        skip_ws(&p);

        if (strcmp(key, "host") == 0) {
            if (!read_json_string(&p, cfg->host, sizeof(cfg->host))) return false;
            cfg->has_host = true;
        } else if (strcmp(key, "host_type") == 0) {
            if (!read_json_string(&p, cfg->host_type, sizeof(cfg->host_type))) return false;
            cfg->has_host_type = true;
        } else if (strcmp(key, "resolution") == 0) {
            if (strncmp(p, "null", 4) == 0) {
                p += 4;
            } else {
                if (!read_json_string(&p, cfg->resolution, sizeof(cfg->resolution))) return false;
                cfg->has_resolution = true;
            }
        } else if (strcmp(key, "fps") == 0) {
            if (strncmp(p, "null", 4) == 0) {
                p += 4;
            } else {
                long v = 0;
                if (!read_json_int(&p, &v) || v < INT_MIN || v > INT_MAX) return false;
                cfg->fps = (int)v;
                cfg->has_fps = true;
            }
        } else if (strcmp(key, "bitrate") == 0) {
            if (strncmp(p, "null", 4) == 0) {
                p += 4;
            } else {
                long v = 0;
                if (!read_json_int(&p, &v) || v < INT_MIN || v > INT_MAX) return false;
                cfg->bitrate = (int)v;
                cfg->has_bitrate = true;
            }
        } else if (strcmp(key, "codec") == 0) {
            if (strncmp(p, "null", 4) == 0) {
                p += 4;
            } else {
                if (!read_json_string(&p, cfg->codec, sizeof(cfg->codec))) return false;
                cfg->has_codec = true;
            }
        } else if (strcmp(key, "regist_key") == 0) {
            if (strncmp(p, "null", 4) == 0) {
                p += 4;
            } else {
                if (!read_json_string(&p, cfg->regist_key, sizeof(cfg->regist_key))) return false;
                cfg->has_regist_key = true;
            }
        } else if (strcmp(key, "rp_key") == 0) {
            if (strncmp(p, "null", 4) == 0) {
                p += 4;
            } else {
                if (!read_json_string(&p, cfg->rp_key, sizeof(cfg->rp_key))) return false;
                cfg->has_rp_key = true;
            }
        } else {
            if (!skip_json_value(&p, 0)) return false;
        }

        skip_ws(&p);
        if (*p == ',') {
            p++;
            continue;
        }
        if (*p == '}') {
            p++;
            skip_ws(&p);
            return *p == '\0';
        }
        return false;
    }
}

static bool valid_host(const char *h) {
    if (!h || !*h) return false;
    size_t len = strlen(h);
    if (len > 253) return false;
    if (h[0] == '-' || h[0] == '.') return false;
    if (strstr(h, "..") != NULL) return false;
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)h[i];
        if (!(isalnum(c) || c == '.' || c == ':' || c == '-')) return false;
    }
    return true;
}

static bool valid_secret_key(const char *k) {
    if (!k || !*k) return false;
    size_t len = strlen(k);
    if (len > 128) return false;
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)k[i];
        if (!(isalnum(c) || c == '+' || c == '/' || c == '=' || c == '_' || c == '-')) {
            return false;
        }
    }
    return true;
}

static int hex_nibble(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return 10 + (c - 'a');
    if (c >= 'A' && c <= 'F') return 10 + (c - 'A');
    return -1;
}

/* If rp_key is 32 hex chars (16 raw bytes), encode it to standard 24-char
 * base64 as required by chiaki / chiaki-ng --morning. Otherwise copy through. */
static bool format_morning_b64(const char *rp_key, char *out, size_t out_sz) {
    static const char B64[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    size_t len = strlen(rp_key);
    bool is_hex16 = (len == 32);
    uint8_t raw[16] = {0};
    if (is_hex16) {
        for (size_t i = 0; i < 16; i++) {
            int hi = hex_nibble(rp_key[i * 2]);
            int lo = hex_nibble(rp_key[i * 2 + 1]);
            if (hi < 0 || lo < 0) {
                is_hex16 = false;
                break;
            }
            raw[i] = (uint8_t)((hi << 4) | lo);
        }
    }
    if (is_hex16) {
        if (out_sz < 25) return false;
        size_t o = 0;
        for (size_t i = 0; i < 15; i += 3) {
            uint32_t v = ((uint32_t)raw[i] << 16) | ((uint32_t)raw[i + 1] << 8) | raw[i + 2];
            out[o++] = B64[(v >> 18) & 0x3F];
            out[o++] = B64[(v >> 12) & 0x3F];
            out[o++] = B64[(v >> 6) & 0x3F];
            out[o++] = B64[v & 0x3F];
        }
        uint32_t last = (uint32_t)raw[15] << 16;
        out[o++] = B64[(last >> 18) & 0x3F];
        out[o++] = B64[(last >> 12) & 0x3F];
        out[o++] = '=';
        out[o++] = '=';
        out[o] = '\0';
        return true;
    }
    if (len + 1 > out_sz) return false;
    memcpy(out, rp_key, len + 1);
    return true;
}

static bool write_chiaki_conf(char *home_out, size_t home_sz,
                              const char *resolution, int fps, int bitrate, const char *codec) {
    if (snprintf(home_out, home_sz, "%s/couchmix-chiaki-%ld",
                 COUCHMIX_CHIAKI_HOME_BASE, (long)getpid()) >= (int)home_sz) {
        return false;
    }
    char cfg_root[PATH_MAX + 32], chiaki_dir[PATH_MAX + 48], conf_path[PATH_MAX + 64];
    if (snprintf(cfg_root, sizeof(cfg_root), "%s/.config", home_out) >= (int)sizeof(cfg_root)) return false;
    if (snprintf(chiaki_dir, sizeof(chiaki_dir), "%s/Chiaki", cfg_root) >= (int)sizeof(chiaki_dir)) return false;
    if (snprintf(conf_path, sizeof(conf_path), "%s/Chiaki.conf", chiaki_dir) >= (int)sizeof(conf_path)) return false;

    if (mkdir(home_out, 0700) != 0 && errno != EEXIST) return false;
    if (mkdir(cfg_root, 0700) != 0 && errno != EEXIST) return false;
    if (mkdir(chiaki_dir, 0700) != 0 && errno != EEXIST) return false;

    int res_code = 4; /* 1080p */
    if (strcmp(resolution, "540p") == 0) res_code = 2;
    else if (strcmp(resolution, "720p") == 0) res_code = 3;

    int fd = open(conf_path, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) return false;
    char body[512];
    int n = snprintf(
        body, sizeof(body),
        "[settings]\n"
        "video_resolution=%d\n"
        "video_fps=%d\n"
        "video_bitrate=%d\n"
        "video_codec=%s\n"
        "hardware_decoder=vaapi\n",
        res_code, fps, bitrate, codec);
    bool ok = (n > 0 && n < (int)sizeof(body));
    size_t off = 0;
    while (ok && off < (size_t)n) {
        ssize_t w = write(fd, body + off, (size_t)n - off);
        if (w <= 0) {
            if (w < 0 && errno == EINTR) continue;
            ok = false;
            break;
        }
        off += (size_t)w;
    }
    close(fd);
    return ok;
}

static const char *find_chiaki(void) {
#ifdef COUCHMIX_CHIAKI_BIN
    if (access(COUCHMIX_CHIAKI_BIN, X_OK) == 0) return COUCHMIX_CHIAKI_BIN;
    return NULL;
#else
    static const char *CANDIDATES[] = {
        "/usr/lib/couchmix/runtimes/bin/chiaki-ng",
        "/usr/bin/chiaki-ng",
        "/usr/local/bin/chiaki-ng",
        "/usr/bin/chiaki",
        "/usr/local/bin/chiaki",
        NULL
    };
    for (int i = 0; CANDIDATES[i]; i++) {
        if (access(CANDIDATES[i], X_OK) == 0) return CANDIDATES[i];
    }
    return NULL;
#endif
}

/* Read /run/chiaki-creds/creds.json if mounted. Returns:
 *   1 = loaded and parsed successfully
 *   0 = creds mount or file absent (ENOENT/ENOTDIR)
 *  -1 = present but invalid/malformed/non-regular (refuse launch!)
 */
static int load_mounted_creds(struct chiaki_cfg *cfg) {
    int dirfd = open(COUCHMIX_CHIAKI_CREDS_DIR, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (dirfd < 0) {
        return (errno == ENOENT || errno == ENOTDIR) ? 0 : -1;
    }
    int fd = openat(dirfd, "creds.json", O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    int err = errno;
    close(dirfd);
    if (fd < 0) {
        return (err == ENOENT || err == ENOTDIR) ? 0 : -1;
    }
    char buf[MAX_JSON_BYTES + 2];
    bool read_ok = read_bounded_json_fd(fd, buf, sizeof(buf));
    close(fd);
    if (!read_ok) return -1;
    if (!parse_chiaki_json_overlay(buf, cfg)) return -1;
    return 1;
}

int main(int argc, char **argv) {
    if (argc != 2 || !valid_payload(argv[1])) {
        fprintf(stderr, "usage: couchmix-chiaki /app/payload/<stream>.json\n");
        return 2;
    }

    const char *payload = argv[1];
    int err = 0;
    int fd = open_payload_rel(payload + PAYLOAD_PREFIX_LEN, &err);
    if (fd < 0) {
        if (err == ENOENT || err == ENOTDIR) {
            fprintf(stderr, "couchmix-chiaki: descriptor not found: %s\n", payload);
            return 127;
        }
        fprintf(stderr, "couchmix-chiaki: refused descriptor path: %s\n", payload);
        return 2;
    }

    char buf[MAX_JSON_BYTES + 2];
    bool read_ok = read_bounded_json_fd(fd, buf, sizeof(buf));
    close(fd);
    if (!read_ok) {
        fprintf(stderr, "couchmix-chiaki: invalid descriptor size\n");
        return 2;
    }

    struct chiaki_cfg cfg;
    memset(&cfg, 0, sizeof(cfg));
    if (!parse_chiaki_json_overlay(buf, &cfg)) {
        fprintf(stderr, "couchmix-chiaki: malformed JSON descriptor\n");
        return 2;
    }

    int creds_rc = load_mounted_creds(&cfg);
    if (creds_rc < 0) {
        fprintf(stderr, "couchmix-chiaki: malformed or refused credentials file\n");
        return 2;
    }

    if (!cfg.has_host || !valid_host(cfg.host)) {
        fprintf(stderr, "couchmix-chiaki: invalid or missing host\n");
        return 2;
    }
    if (!cfg.has_host_type || (strcmp(cfg.host_type, "ps4") != 0 && strcmp(cfg.host_type, "ps5") != 0)) {
        fprintf(stderr, "couchmix-chiaki: host_type must be \"ps4\" or \"ps5\"\n");
        return 2;
    }

    const char *resolution = "1080p";
    if (cfg.has_resolution) {
        if (strcmp(cfg.resolution, "540p") != 0 &&
            strcmp(cfg.resolution, "720p") != 0 &&
            strcmp(cfg.resolution, "1080p") != 0) {
            fprintf(stderr, "couchmix-chiaki: unsupported resolution\n");
            return 2;
        }
        resolution = cfg.resolution;
    }

    int fps = 60;
    if (cfg.has_fps) {
        if (cfg.fps != 30 && cfg.fps != 60) {
            fprintf(stderr, "couchmix-chiaki: fps must be 30 or 60\n");
            return 2;
        }
        fps = cfg.fps;
    }

    int bitrate = 15000;
    if (cfg.has_bitrate) {
        if (cfg.bitrate < 2000 || cfg.bitrate > 50000) {
            fprintf(stderr, "couchmix-chiaki: bitrate must be 2000..50000\n");
            return 2;
        }
        bitrate = cfg.bitrate;
    }

    const char *codec = (strcmp(cfg.host_type, "ps5") == 0) ? "h265" : "h264";
    if (cfg.has_codec) {
        if (strcmp(cfg.codec, "h264") != 0 && strcmp(cfg.codec, "h265") != 0) {
            fprintf(stderr, "couchmix-chiaki: codec must be \"h264\" or \"h265\"\n");
            return 2;
        }
        codec = cfg.codec;
    }

    if (!cfg.has_regist_key || !valid_secret_key(cfg.regist_key)) {
        fprintf(stderr, "couchmix-chiaki: invalid or missing regist_key\n");
        return 2;
    }
    if (!cfg.has_rp_key || !valid_secret_key(cfg.rp_key)) {
        fprintf(stderr, "couchmix-chiaki: invalid or missing rp_key\n");
        return 2;
    }

    char rp_key_b64[160];
    if (!format_morning_b64(cfg.rp_key, rp_key_b64, sizeof(rp_key_b64))) {
        fprintf(stderr, "couchmix-chiaki: invalid rp_key encoding\n");
        return 2;
    }

    const char *bin = find_chiaki();
    if (!bin) {
        fprintf(stderr, "couchmix-chiaki: chiaki / chiaki-ng binary is not installed\n");
        return 127;
    }

    char home_dir[PATH_MAX];
    if (!write_chiaki_conf(home_dir, sizeof(home_dir), resolution, fps, bitrate, codec)) {
        fprintf(stderr, "couchmix-chiaki: failed writing per-launch Chiaki.conf\n");
        return 1;
    }

    char xdg_cfg[PATH_MAX + 32], xdg_data[PATH_MAX + 32];
    if (snprintf(xdg_cfg, sizeof(xdg_cfg), "%s/.config", home_dir) >= (int)sizeof(xdg_cfg) ||
        snprintf(xdg_data, sizeof(xdg_data), "%s/.local/share", home_dir) >= (int)sizeof(xdg_data)) {
        return 1;
    }
    setenv("HOME", home_dir, 1);
    setenv("XDG_CONFIG_HOME", xdg_cfg, 1);
    setenv("XDG_DATA_HOME", xdg_data, 1);
    setenv("QT_QPA_PLATFORM", "wayland", 1);
    setenv("SDL_VIDEODRIVER", "wayland", 1);
    unsetenv("CHIAKI_REGIST_KEY");
    unsetenv("CHIAKI_RP_KEY");
    unsetenv("CHIAKI_HW_DECODE");

    const char *base = strrchr(bin, '/');
    base = base ? base + 1 : bin;
    bool is_chiaki_ng = (strstr(base, "chiaki-ng") != NULL);

    char *exec_argv[16];
    int n = 0;
    exec_argv[n++] = (char *)bin;
    exec_argv[n++] = "--fullscreen";
    if (is_chiaki_ng) {
        exec_argv[n++] = "--exit-app-on-stream-exit";
    }
    exec_argv[n++] = "--registkey";
    exec_argv[n++] = cfg.regist_key;
    exec_argv[n++] = "--morning";
    exec_argv[n++] = rp_key_b64;
    exec_argv[n++] = "stream";
    exec_argv[n++] = cfg.host;
    exec_argv[n] = NULL;

    execv(bin, exec_argv);
    perror("couchmix-chiaki: execv");
    return 126;
}
