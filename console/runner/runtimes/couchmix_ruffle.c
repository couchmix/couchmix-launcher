/*
 * couchmix-ruffle: console adapter for Flash .swf games via native Ruffle
 * desktop (MIT/Apache-2.0, docs/MILESTONE_023.md).
 *
 * Validates optional --keymap <allowlisted> and that the .swf path is strictly
 * inside /app/payload/ without traversal, redirects HOME/XDG_DATA_HOME/
 * XDG_CONFIG_HOME into /save, and execs the console-owned Ruffle binary with
 * --fullscreen --no-gui <payload> while preserving LD_PRELOAD.
 */

#define _GNU_SOURCE
#include <limits.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <unistd.h>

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

static bool valid_payload(const char *p) {
    if (!p || strncmp(p, "/app/payload/", 13) != 0) return false;
    if (strstr(p, "..") != NULL || strchr(p, '\\') != NULL) return false;
    size_t len = strlen(p);
    if (len <= 13 || len >= PATH_MAX) return false;
    return has_suffix_ci(p, ".swf");
}

static const char *find_ruffle(void) {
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

    const char *bin = find_ruffle();
    if (!bin) {
        fprintf(stderr, "couchmix-ruffle: ruffle binary is not installed\n");
        return 127;
    }

    setenv("HOME", "/save", 1);
    setenv("XDG_DATA_HOME", "/save", 1);
    setenv("XDG_CONFIG_HOME", "/save", 1);
    if (strcmp(keymap, "none") != 0) {
        setenv("COUCHMIX_KEYMAP", keymap, 1);
    }

    char *exec_argv[] = {
        (char *)bin,
        "--fullscreen",
        "--no-gui",
        (char *)payload,
        NULL
    };
    execv(bin, exec_argv);
    perror("couchmix-ruffle: execv");
    return 126;
}
