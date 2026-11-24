/*
 * couchmix-tic80: console adapter for TIC-80 .tic cartridges (MIT).
 *
 * Validates that the cartridge path is strictly inside /app/payload/ ending
 * in .tic, redirects persistent cart storage into /save, and execs the
 * installed native TIC-80 binary in play-only fullscreen mode while preserving
 * LD_PRELOAD (couchmix-shim.so).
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
    return has_suffix_ci(p, ".tic");
}

static const char *find_tic80(void) {
    static const char *CANDIDATES[] = {
        "/usr/lib/couchmix/runtimes/bin/tic80",
        "/usr/bin/tic80",
        "/usr/local/bin/tic80",
        NULL
    };
    for (int i = 0; CANDIDATES[i]; i++) {
        if (access(CANDIDATES[i], X_OK) == 0) return CANDIDATES[i];
    }
    return NULL;
}

int main(int argc, char **argv) {
    if (argc != 2 || !valid_payload(argv[1])) {
        fprintf(stderr, "usage: couchmix-tic80 /app/payload/<game>.tic\n");
        return 2;
    }
    const char *bin = find_tic80();
    if (!bin) {
        fprintf(stderr, "couchmix-tic80: tic80 binary is not installed\n");
        return 127;
    }
    setenv("HOME", "/save", 1);
    setenv("XDG_DATA_HOME", "/save", 1);
    setenv("XDG_CONFIG_HOME", "/save", 1);

    /* Launch straight into the cartridge in fullscreen, skipping boot/editor. */
    char *exec_argv[] = {
        (char *)bin,
        "--fullscreen",
        "--skip",
        "--fs=/save",
        "--cmd=run",
        argv[1],
        NULL
    };
    execv(bin, exec_argv);
    perror("couchmix-tic80: execv");
    return 126;
}
