/*
 * couchmix-ruffle: console adapter for Flash .swf games via native Ruffle
 * desktop (MIT/Apache-2.0, docs/MILESTONE_023.md).
 *
 * Validates optional --keymap <allowlisted> and that the .swf path is strictly
 * inside /app/payload/ without traversal (rejecting '.' and '..' segments),
 * translates the keymap preset into Ruffle's real --gamepad-button CLI flags
 * (no silent no-op env exports), redirects HOME/XDG_DATA_HOME/XDG_CONFIG_HOME
 * into /save, and execs Ruffle with --fullscreen --no-gui while preserving
 * LD_PRELOAD.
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

#ifndef COUCHMIX_PAYLOAD_ROOT
#define COUCHMIX_PAYLOAD_ROOT "/app/payload"
#endif

#define PAYLOAD_PREFIX COUCHMIX_PAYLOAD_ROOT "/"
#define PAYLOAD_PREFIX_LEN (sizeof(PAYLOAD_PREFIX) - 1)

static bool has_suffix_ci(const char *s, const char *suf) {
    size_t sl = strlen(s), fl = strlen(suf);
    if (sl < fl) return false;
    return strcasecmp(s + sl - fl, suf) == 0;
}

static bool valid_keymap(const char *km) {
    if (!km || !*km) return false;
    static const char *ALLOWED[] = {
        "none", "arrows-zx", "arrows-space", "wasd-space", "wasd-jk", NULL
    };
    for (int i = 0; ALLOWED[i]; i++) {
        if (strcmp(km, ALLOWED[i]) == 0) return true;
    }
    return false;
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
    return has_suffix_ci(p, ".swf");
}

/* Open a relative path strictly under COUCHMIX_PAYLOAD_ROOT component-by-component with O_NOFOLLOW. */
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

static const char *find_ruffle(void) {
#ifdef COUCHMIX_RUFFLE_BIN
    if (access(COUCHMIX_RUFFLE_BIN, X_OK) == 0) return COUCHMIX_RUFFLE_BIN;
    return NULL;
#else
    static const char *CANDIDATES[] = {
        "/usr/lib/couchmix/runtimes/bin/ruffle",
        "/usr/bin/ruffle",
        "/usr/local/bin/ruffle",
        NULL
    };
    for (int i = 0; CANDIDATES[i]; i++) {
        if (access(CANDIDATES[i], X_OK) == 0) return CANDIDATES[i];
    }
    return NULL;
#endif
}

static void append_keymap_flags(const char *keymap, char **argv, int *argc, int cap) {
    static const char *ARROWS_ZX[] = {
        "dpad-up=arrow-up", "dpad-down=arrow-down",
        "dpad-left=arrow-left", "dpad-right=arrow-right",
        "south=z", "east=x", "start=return", NULL
    };
    static const char *ARROWS_SPACE[] = {
        "dpad-up=arrow-up", "dpad-down=arrow-down",
        "dpad-left=arrow-left", "dpad-right=arrow-right",
        "south=space", "east=return", "start=return", NULL
    };
    static const char *WASD_SPACE[] = {
        "dpad-up=w", "dpad-down=s",
        "dpad-left=a", "dpad-right=d",
        "south=space", "east=return", "start=return", NULL
    };
    static const char *WASD_JK[] = {
        "dpad-up=w", "dpad-down=s",
        "dpad-left=a", "dpad-right=d",
        "south=j", "east=k", "start=return", NULL
    };

    const char **pairs = NULL;
    if (strcmp(keymap, "arrows-zx") == 0) {
        pairs = ARROWS_ZX;
    } else if (strcmp(keymap, "arrows-space") == 0) {
        pairs = ARROWS_SPACE;
    } else if (strcmp(keymap, "wasd-space") == 0) {
        pairs = WASD_SPACE;
    } else if (strcmp(keymap, "wasd-jk") == 0) {
        pairs = WASD_JK;
    } else {
        return;
    }
    for (int i = 0; pairs[i] && (*argc + 2 < cap); i++) {
        argv[(*argc)++] = "--gamepad-button";
        argv[(*argc)++] = (char *)pairs[i];
    }
}

int main(int argc, char **argv) {
    const char *keymap = "none";
    const char *payload = NULL;
    bool seen_keymap = false;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--keymap") == 0) {
            if (seen_keymap || i + 1 >= argc) {
                fprintf(stderr, "usage: couchmix-ruffle [--keymap <preset>] /app/payload/<game>.swf\n");
                return 2;
            }
            keymap = argv[++i];
            seen_keymap = true;
        } else if (argv[i][0] == '-') {
            fprintf(stderr, "couchmix-ruffle: unknown argument %s\n", argv[i]);
            return 2;
        } else if (!payload) {
            payload = argv[i];
        } else {
            fprintf(stderr, "couchmix-ruffle: unexpected argument %s\n", argv[i]);
            return 2;
        }
    }

    if (!valid_keymap(keymap)) {
        fprintf(stderr, "couchmix-ruffle: unsupported keymap %s\n", keymap);
        return 2;
    }
    if (!valid_payload(payload)) {
        fprintf(stderr, "usage: couchmix-ruffle [--keymap <preset>] /app/payload/<game>.swf\n");
        return 2;
    }

    int err = 0;
    int pfd = open_payload_rel(payload + PAYLOAD_PREFIX_LEN, &err);
    if (pfd < 0) {
        if (err == ENOENT || err == ENOTDIR) {
            fprintf(stderr, "couchmix-ruffle: payload not found: %s\n", payload);
            return 127;
        }
        fprintf(stderr, "couchmix-ruffle: refused payload path: %s\n", payload);
        return 2;
    }
    close(pfd);

    const char *bin = find_ruffle();
    if (!bin) {
        fprintf(stderr, "couchmix-ruffle: ruffle binary is not installed\n");
        return 127;
    }

    setenv("HOME", "/save", 1);
    setenv("XDG_DATA_HOME", "/save", 1);
    setenv("XDG_CONFIG_HOME", "/save", 1);
    unsetenv("COUCHMIX_KEYMAP");

    char *exec_argv[32];
    int n = 0;
    exec_argv[n++] = (char *)bin;
    exec_argv[n++] = "--fullscreen";
    exec_argv[n++] = "--no-gui";
    append_keymap_flags(keymap, exec_argv, &n, 30);
    exec_argv[n++] = (char *)payload;
    exec_argv[n] = NULL;

    execv(bin, exec_argv);
    perror("couchmix-ruffle: execv");
    return 126;
}
