/*
 * couchmix-love: console adapter for LÖVE 11.x .love games (zlib).
 *
 * Validates that the archive path is strictly inside /app/payload/ ending in
 * .love, points XDG_DATA_HOME/XDG_CONFIG_HOME at /save so love.filesystem
 * writes stay inside Couchmix's per-profile save directory, and execs the
 * installed native LÖVE binary with LD_PRELOAD (couchmix-shim.so) intact.
 */

#define _GNU_SOURCE
#include <limits.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static bool has_suffix_ci(const char *s, const char *suf) {
    size_t sl = strlen(s), fl = strlen(suf);
    if (sl < fl) return false;
    return strcasecmp(s + sl - fl, suf) == 0;
}

static bool valid_payload(const char *p) {
    if (!p || strncmp(p, "/app/payload/", 13) != 0) return false;
    if (strstr(p, "..") != NULL) return false;
    if (strlen(p) >= PATH_MAX) return false;
    return has_suffix_ci(p, ".love");
}

static const char *find_love(void) {
    static const char *CANDIDATES[] = {
        "/usr/lib/couchmix/runtimes/bin/love",
        "/usr/bin/love",
        "/usr/bin/love-11.5",
        "/usr/local/bin/love",
        NULL
    };
    for (int i = 0; CANDIDATES[i]; i++) {
        if (access(CANDIDATES[i], X_OK) == 0) return CANDIDATES[i];
    }
    return NULL;
}

int main(int argc, char **argv) {
    if (argc != 2 || !valid_payload(argv[1])) {
        fprintf(stderr, "usage: couchmix-love /app/payload/<game>.love\n");
        return 2;
    }
    const char *bin = find_love();
    if (!bin) {
        fprintf(stderr, "couchmix-love: love binary is not installed\n");
        return 127;
    }
    setenv("HOME", "/save", 1);
    setenv("XDG_DATA_HOME", "/save", 1);
    setenv("XDG_CONFIG_HOME", "/save", 1);

    char *exec_argv[] = {
        (char *)bin,
        argv[1],
        NULL
    };
    execv(bin, exec_argv);
    perror("couchmix-love: execv");
    return 126;
}
