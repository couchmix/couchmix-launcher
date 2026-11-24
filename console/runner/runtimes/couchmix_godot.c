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

static bool valid_payload(const char *p) {
    if (!p || strncmp(p, "/app/payload/", 13) != 0) return false;
    if (strstr(p, "..") != NULL || strchr(p, '\\') != NULL) return false;
    size_t len = strlen(p);
    if (len <= 13 || len >= PATH_MAX) return false;
    return has_suffix_ci(p, ".pck");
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
