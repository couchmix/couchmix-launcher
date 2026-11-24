/*
 * couchmix-godot: console adapter for Godot 3 / Godot 4 .pck packs (MIT).
 *
 * Validates --adapter godot-3|godot-4 and that the .pck path is strictly
 * inside /app/payload/ without traversal, locates the pinned console-owned
 * ARM64 export template from strict allowlisted system paths, points
 * HOME/XDG_DATA_HOME/XDG_CONFIG_HOME at /save, and execs the template with
 * --main-pack <payload> --fullscreen while preserving LD_PRELOAD.
 */

#define _GNU_SOURCE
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

#define PAYLOAD_ROOT "/app/payload"
#define PAYLOAD_PREFIX "/app/payload/"
#define PAYLOAD_PREFIX_LEN 13

static bool has_suffix_ci(const char *s, const char *suf) {
    size_t sl = strlen(s), fl = strlen(suf);
    if (sl < fl) return false;
    return strcasecmp(s + sl - fl, suf) == 0;
}

static bool valid_rel_inside(const char *rel) {
    if (!rel || !*rel || rel[0] == '/' || strlen(rel) >= PATH_MAX - PAYLOAD_PREFIX_LEN) return false;
    if (strchr(rel, '\\') != NULL) return false;
    const char *p = rel;
    while (*p) {
        const char *slash = strchr(p, '/');
        size_t len = slash ? (size_t)(slash - p) : strlen(p);
        if (len == 0) return false;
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
    if (strstr(p, "..") != NULL || strchr(p, '\\') != NULL) return false;
    if (!valid_rel_inside(p + PAYLOAD_PREFIX_LEN)) return false;
    return has_suffix_ci(p, ".pck");
}

/* Open a relative path strictly under /app/payload component-by-component with O_NOFOLLOW. */
static int open_payload_rel(const char *rel, int *out_err) {
    int dirfd = open(PAYLOAD_ROOT, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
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

static const char *find_template(const char *adapter) {
    static const char *GODOT4_CANDIDATES[] = {
        "/usr/lib/couchmix/runtimes/bin/godot4-template",
        "/usr/bin/godot4-template",
        "/usr/local/bin/godot4-template",
        NULL
    };
    static const char *GODOT3_CANDIDATES[] = {
        "/usr/lib/couchmix/runtimes/bin/godot3-template",
        "/usr/bin/godot3-template",
        "/usr/local/bin/godot3-template",
        NULL
    };
    const char **cands = NULL;
    if (strcmp(adapter, "godot-4") == 0) {
        cands = GODOT4_CANDIDATES;
    } else if (strcmp(adapter, "godot-3") == 0) {
        cands = GODOT3_CANDIDATES;
    } else {
        return NULL;
    }
    for (int i = 0; cands[i]; i++) {
        if (access(cands[i], X_OK) == 0) return cands[i];
    }
    return NULL;
}

int main(int argc, char **argv) {
    if (argc != 4 || strcmp(argv[1], "--adapter") != 0) {
        fprintf(stderr, "usage: couchmix-godot --adapter godot-3|godot-4 /app/payload/<game>.pck\n");
        return 2;
    }
    const char *adapter = argv[2];
    const char *payload = argv[3];
    if (strcmp(adapter, "godot-3") != 0 && strcmp(adapter, "godot-4") != 0) {
        fprintf(stderr, "couchmix-godot: unsupported adapter %s\n", adapter);
        return 2;
    }
    if (!valid_payload(payload)) {
        fprintf(stderr, "couchmix-godot: refused payload path %s\n", payload);
        return 2;
    }

    int err = 0;
    int pfd = open_payload_rel(payload + PAYLOAD_PREFIX_LEN, &err);
    if (pfd < 0) {
        if (err == ENOENT || err == ENOTDIR) {
            fprintf(stderr, "couchmix-godot: payload not found: %s\n", payload);
            return 127;
        }
        fprintf(stderr, "couchmix-godot: refused payload path: %s\n", payload);
        return 2;
    }
    close(pfd);

    const char *bin = find_template(adapter);
    if (!bin) {
        fprintf(stderr, "couchmix-godot: %s export template binary is not installed\n", adapter);
        return 127;
    }

    setenv("HOME", "/save", 1);
    setenv("XDG_DATA_HOME", "/save", 1);
    setenv("XDG_CONFIG_HOME", "/save", 1);

    char *exec_argv[] = {
        (char *)bin,
        "--main-pack",
        (char *)payload,
        "--fullscreen",
        NULL
    };
    execv(bin, exec_argv);
    perror("couchmix-godot: execv");
    return 126;
}
