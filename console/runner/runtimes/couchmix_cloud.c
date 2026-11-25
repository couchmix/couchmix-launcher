/*
 * couchmix-cloud: console adapter for Xbox Cloud Gaming (xCloud) and
 * GeForce NOW WebRTC streams (docs/MILESTONE_024.md).
 *
 * Validates --adapter cloud-xcloud|cloud-gfn and /app/payload/<file>.json
 * component-by-component with O_NOFOLLOW + S_ISREG (rejecting '.' and '..'
 * path segments), parses a bounded 16 KiB JSON descriptor, enforces a strict
 * HTTPS origin allowlist per adapter, stores browser state strictly under
 * /run/cloud-profile (never /save, so cloud_sign_out revokes cookies cleanly),
 * prefers Debian Trixie's real /usr/bin/chromium with full WebRTC + Gamepad
 * API (--ozone-platform=wayland --kiosk --no-sandbox --disable-dev-shm-usage
 * --autoplay-policy=no-user-gesture-required --user-data-dir=/run/cloud-profile),
 * and sets WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS=1 when falling back to cog.
 */

#define _GNU_SOURCE
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <unistd.h>

#ifndef COUCHMIX_PAYLOAD_ROOT
#define COUCHMIX_PAYLOAD_ROOT "/app/payload"
#endif

#ifndef COUCHMIX_CLOUD_PROFILE_DIR
#define COUCHMIX_CLOUD_PROFILE_DIR "/run/cloud-profile"
#endif

#define PAYLOAD_PREFIX COUCHMIX_PAYLOAD_ROOT "/"
#define PAYLOAD_PREFIX_LEN (sizeof(PAYLOAD_PREFIX) - 1)
#define MAX_JSON_BYTES 16384
#define MAX_JSON_DEPTH 32
#define MAX_URL_LEN 2048

struct cloud_cfg {
    char url[MAX_URL_LEN];
    char preset[32];
    bool has_url;
    bool has_preset;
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

static bool parse_cloud_json(const char *json, struct cloud_cfg *cfg) {
    memset(cfg, 0, sizeof(*cfg));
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

        if (strcmp(key, "url") == 0) {
            if (!read_json_string(&p, cfg->url, sizeof(cfg->url))) return false;
            cfg->has_url = true;
        } else if (strcmp(key, "preset") == 0) {
            if (strncmp(p, "null", 4) == 0) {
                p += 4;
            } else {
                if (!read_json_string(&p, cfg->preset, sizeof(cfg->preset))) return false;
                cfg->has_preset = true;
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

static bool valid_cloud_url(const char *adapter, const char *url) {
    if (!url || !*url) return false;
    size_t len = strlen(url);
    if (len >= MAX_URL_LEN) return false;

    const char *prefix = NULL;
    if (strcmp(adapter, "cloud-xcloud") == 0) {
        prefix = "https://www.xbox.com/";
    } else if (strcmp(adapter, "cloud-gfn") == 0) {
        prefix = "https://play.geforcenow.com/";
    } else {
        return false;
    }
    if (strncmp(url, prefix, strlen(prefix)) != 0) return false;

    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)url[i];
        if (c <= 0x20 || c >= 0x7f) return false;
        if (c == '@' || c == '\\' || c == '<' || c == '>' || c == '"' || c == '\'' || c == '`') {
            return false;
        }
    }
    return true;
}

static const char *find_browser(void) {
#ifdef COUCHMIX_CLOUD_BROWSER
    if (access(COUCHMIX_CLOUD_BROWSER, X_OK) == 0) return COUCHMIX_CLOUD_BROWSER;
    return NULL;
#else
    static const char *CANDIDATES[] = {
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
        "/usr/lib/couchmix/runtimes/bin/couchmix-cloud-browser",
        "/usr/bin/cog",
        NULL
    };
    for (int i = 0; CANDIDATES[i]; i++) {
        if (access(CANDIDATES[i], X_OK) == 0) return CANDIDATES[i];
    }
    return NULL;
#endif
}

int main(int argc, char **argv) {
    if (argc != 4 || strcmp(argv[1], "--adapter") != 0) {
        fprintf(stderr, "usage: couchmix-cloud --adapter cloud-xcloud|cloud-gfn /app/payload/<game>.json\n");
        return 2;
    }

    const char *adapter = argv[2];
    const char *payload = argv[3];
    if (strcmp(adapter, "cloud-xcloud") != 0 && strcmp(adapter, "cloud-gfn") != 0) {
        fprintf(stderr, "couchmix-cloud: unsupported adapter %s\n", adapter);
        return 2;
    }
    if (!valid_payload(payload)) {
        fprintf(stderr, "couchmix-cloud: refused payload path %s\n", payload);
        return 2;
    }

    int err = 0;
    int fd = open_payload_rel(payload + PAYLOAD_PREFIX_LEN, &err);
    if (fd < 0) {
        if (err == ENOENT || err == ENOTDIR) {
            fprintf(stderr, "couchmix-cloud: descriptor not found: %s\n", payload);
            return 127;
        }
        fprintf(stderr, "couchmix-cloud: refused descriptor path: %s\n", payload);
        return 2;
    }

    struct stat st;
    if (fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size <= 0 || st.st_size > MAX_JSON_BYTES) {
        close(fd);
        fprintf(stderr, "couchmix-cloud: invalid descriptor size\n");
        return 2;
    }

    char buf[MAX_JSON_BYTES + 2];
    size_t got = 0;
    while (got <= MAX_JSON_BYTES) {
        ssize_t r = read(fd, buf + got, (MAX_JSON_BYTES + 1) - got);
        if (r < 0) {
            if (errno == EINTR) continue;
            close(fd);
            fprintf(stderr, "couchmix-cloud: failed reading descriptor\n");
            return 2;
        }
        if (r == 0) break;
        got += (size_t)r;
    }
    close(fd);
    if (got == 0 || got > MAX_JSON_BYTES) {
        fprintf(stderr, "couchmix-cloud: descriptor exceeds %d bytes\n", MAX_JSON_BYTES);
        return 2;
    }
    buf[got] = '\0';

    struct cloud_cfg cfg;
    if (!parse_cloud_json(buf, &cfg)) {
        fprintf(stderr, "couchmix-cloud: malformed JSON descriptor\n");
        return 2;
    }
    if (!cfg.has_url || !valid_cloud_url(adapter, cfg.url)) {
        fprintf(stderr, "couchmix-cloud: refused URL outside %s origin allowlist\n", adapter);
        return 2;
    }

    const char *preset = "1080p60";
    if (cfg.has_preset) {
        if (strcmp(cfg.preset, "720p60") != 0 && strcmp(cfg.preset, "1080p60") != 0) {
            fprintf(stderr, "couchmix-cloud: unsupported preset\n");
            return 2;
        }
        preset = cfg.preset;
    }

    const char *bin = find_browser();
    if (!bin) {
        fprintf(stderr, "couchmix-cloud: no cloud browser binary is installed\n");
        return 127;
    }

    setenv("HOME", COUCHMIX_CLOUD_PROFILE_DIR, 1);
    setenv("XDG_DATA_HOME", COUCHMIX_CLOUD_PROFILE_DIR, 1);
    setenv("XDG_CONFIG_HOME", COUCHMIX_CLOUD_PROFILE_DIR, 1);
    (void)mkdir(COUCHMIX_CLOUD_PROFILE_DIR, 0700);

    const char *base = strrchr(bin, '/');
    base = base ? base + 1 : bin;

    if (strstr(base, "chromium") != NULL) {
        char user_data_arg[PATH_MAX + 32];
        if (snprintf(user_data_arg, sizeof(user_data_arg),
                     "--user-data-dir=%s", COUCHMIX_CLOUD_PROFILE_DIR) >= (int)sizeof(user_data_arg)) {
            return 2;
        }
        char *exec_argv[] = {
            (char *)bin,
            "--ozone-platform=wayland",
            "--kiosk",
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--autoplay-policy=no-user-gesture-required",
            "--no-first-run",
            "--disable-translate",
            user_data_arg,
            cfg.url,
            NULL
        };
        execv(bin, exec_argv);
    } else if (strcmp(base, "cog") == 0) {
        /* Couchmix's outer bwrap + seccomp + --unshare-net is the sandbox
         * (with --disable-userns), so disable WPE WebKit's nested inner bwrap. */
        setenv("WEBKIT_DISABLE_SANDBOX_THIS_IS_DANGEROUS", "1", 1);
        char *exec_argv[] = {
            (char *)bin,
            "--platform=wl",
            "--",
            cfg.url,
            NULL
        };
        execv(bin, exec_argv);
    } else {
        char *exec_argv[] = {
            (char *)bin,
            "--fullscreen",
            "--preset", (char *)preset,
            "--",
            cfg.url,
            NULL
        };
        execv(bin, exec_argv);
    }
    perror("couchmix-cloud: execv");
    return 126;
}
