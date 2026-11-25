/*
 * couchmix-portmaster: console adapter for verified ARM64 PortMaster ports
 * (docs/MILESTONE_024.md).
 *
 * Validates that the payload path is strictly inside /app/payload/ ending in
 * .sh or .json (rejecting '.' and '..' path segments, no symlinks). For .json
 * manifests, reads the relative "entry" path strictly inside /app/payload/.
 * Executes .sh entries via /bin/bash (never dash /bin/sh) with Couchmix's
 * PortMaster control layer (controlfolder=/usr/lib/couchmix/runtimes/portmaster,
 * ESUDO="", GAMEDIR=/app/payload, SAVEDIR=/save, DIRECTORY=/app/payload) and
 * a strict sanitized environment preserving LD_PRELOAD and SDL/Wayland vars.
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

extern char **environ;

#ifndef COUCHMIX_PAYLOAD_ROOT
#define COUCHMIX_PAYLOAD_ROOT "/app/payload"
#endif

#ifndef COUCHMIX_PORTMASTER_DIR
#define COUCHMIX_PORTMASTER_DIR "/usr/lib/couchmix/runtimes/portmaster"
#endif

#define PAYLOAD_PREFIX COUCHMIX_PAYLOAD_ROOT "/"
#define PAYLOAD_PREFIX_LEN (sizeof(PAYLOAD_PREFIX) - 1)
#define MAX_JSON_BYTES 65536
#define MAX_ENV_ITEMS 256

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

static bool valid_payload_arg(const char *p) {
    if (!p || strncmp(p, PAYLOAD_PREFIX, PAYLOAD_PREFIX_LEN) != 0) return false;
    if (!valid_rel_inside(p + PAYLOAD_PREFIX_LEN)) return false;
    return has_suffix_ci(p, ".sh") || has_suffix_ci(p, ".json");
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
            default:   return false;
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

/* Parse top-level or simple JSON object key "entry": "<relative path>". */
static bool parse_json_entry(const char *json, char *entry_out, size_t entry_sz) {
    const char *p = json;
    while (*p) {
        if (*p == '"') {
            char key[128];
            const char *saved = p;
            bool ok = read_json_string(&p, key, sizeof(key));
            if (!ok) {
                /* String longer than key buffer: skip it cleanly without copying. */
                p = saved;
                if (!read_json_string(&p, NULL, 0)) return false;
                continue;
            }
            const char *q = p;
            while (*q && isspace((unsigned char)*q)) q++;
            if (*q == ':' && strcmp(key, "entry") == 0) {
                q++;
                while (*q && isspace((unsigned char)*q)) q++;
                if (!read_json_string(&q, entry_out, entry_sz)) return false;
                return valid_rel_inside(entry_out);
            }
        } else {
            p++;
        }
    }
    return false;
}

static bool env_key_is(const char *kv, const char *key) {
    size_t n = strlen(key);
    return strncmp(kv, key, n) == 0 && kv[n] == '=';
}

static bool env_key_has_prefix(const char *kv, const char *prefix) {
    return strncmp(kv, prefix, strlen(prefix)) == 0 && strchr(kv, '=') != NULL;
}

static bool env_is_hardcoded(const char *kv) {
    static const char *FIXED[] = {
        "HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME",
        "controlfolder", "CONTROL_DIR", "ESUDO",
        "GAMEDIR", "SAVEDIR", "DIRECTORY", "directory",
        "PATH", "TMPDIR", NULL
    };
    for (int i = 0; FIXED[i]; i++) {
        if (env_key_is(kv, FIXED[i])) return true;
    }
    return false;
}

static bool env_is_allowed_passthrough(const char *kv) {
    if (env_is_hardcoded(kv)) return false;
    static const char *EXACT[] = {
        "LD_PRELOAD", "SDL_GAMECONTROLLERCONFIG",
        "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "XDG_SESSION_TYPE", "XDG_CACHE_HOME",
        "USER", "LOGNAME", "LANG", "LANGUAGE", "TZ", NULL
    };
    for (int i = 0; EXACT[i]; i++) {
        if (env_key_is(kv, EXACT[i])) return true;
    }
    static const char *PREFIXES[] = {
        "SDL_", "COUCHMIX_", "MESA_", "LIBGL_", "GALLIUM_",
        "EGL_", "LC_", "V3D_", "PAN_", "PANFROST_", NULL
    };
    for (int i = 0; PREFIXES[i]; i++) {
        if (env_key_has_prefix(kv, PREFIXES[i])) return true;
    }
    return false;
}

static void build_sanitized_env(char *envp[MAX_ENV_ITEMS]) {
    size_t n = 0;
    envp[n++] = "HOME=/save";
    envp[n++] = "XDG_DATA_HOME=/save";
    envp[n++] = "XDG_CONFIG_HOME=/save";
    envp[n++] = "controlfolder=" COUCHMIX_PORTMASTER_DIR;
    envp[n++] = "CONTROL_DIR=" COUCHMIX_PORTMASTER_DIR;
    envp[n++] = "ESUDO=";
    envp[n++] = "GAMEDIR=" COUCHMIX_PAYLOAD_ROOT;
    envp[n++] = "SAVEDIR=/save";
    envp[n++] = "DIRECTORY=" COUCHMIX_PAYLOAD_ROOT;
    envp[n++] = "directory=app/payload";
    envp[n++] = "PATH=" COUCHMIX_PORTMASTER_DIR ":/usr/bin:/bin";
    envp[n++] = "TMPDIR=/tmp";
    if (environ) {
        for (size_t i = 0; environ[i] && n + 1 < MAX_ENV_ITEMS; i++) {
            if (env_is_allowed_passthrough(environ[i])) {
                envp[n++] = environ[i];
            }
        }
    }
    envp[n] = NULL;
}

static const char *find_shell(void) {
    static const char *CANDIDATES[] = { "/bin/bash", "/usr/bin/bash", NULL };
    for (int i = 0; CANDIDATES[i]; i++) {
        if (access(CANDIDATES[i], X_OK) == 0) return CANDIDATES[i];
    }
    return NULL;
}

int main(int argc, char **argv) {
    if (argc != 2 || !valid_payload_arg(argv[1])) {
        fprintf(stderr, "usage: couchmix-portmaster /app/payload/<port.sh|port.json>\n");
        return 2;
    }

    const char *payload = argv[1];
    const char *rel = payload + PAYLOAD_PREFIX_LEN;
    char resolved_rel[PATH_MAX - PAYLOAD_PREFIX_LEN];
    char resolved_path[PATH_MAX];

    if (has_suffix_ci(payload, ".json")) {
        int err = 0;
        int fd = open_payload_rel(rel, &err);
        if (fd < 0) {
            if (err == ENOENT || err == ENOTDIR) {
                fprintf(stderr, "couchmix-portmaster: payload manifest not found: %s\n", payload);
                return 127;
            }
            fprintf(stderr, "couchmix-portmaster: refused payload manifest: %s\n", payload);
            return 2;
        }
        char buf[MAX_JSON_BYTES];
        size_t got = 0;
        while (got + 1 < sizeof(buf)) {
            ssize_t r = read(fd, buf + got, sizeof(buf) - 1 - got);
            if (r < 0) {
                if (errno == EINTR) continue;
                close(fd);
                return 2;
            }
            if (r == 0) break;
            got += (size_t)r;
        }
        close(fd);
        buf[got] = '\0';
        if (got == 0 || !parse_json_entry(buf, resolved_rel, sizeof(resolved_rel))) {
            fprintf(stderr, "couchmix-portmaster: invalid or missing \"entry\" in %s\n", payload);
            return 2;
        }
    } else {
        if (snprintf(resolved_rel, sizeof(resolved_rel), "%s", rel) >= (int)sizeof(resolved_rel)) {
            return 2;
        }
    }

    if (snprintf(resolved_path, sizeof(resolved_path), "%s/%s", COUCHMIX_PAYLOAD_ROOT, resolved_rel) >= (int)sizeof(resolved_path)) {
        return 2;
    }

    int err = 0;
    int entry_fd = open_payload_rel(resolved_rel, &err);
    if (entry_fd < 0) {
        if (err == ENOENT || err == ENOTDIR) {
            fprintf(stderr, "couchmix-portmaster: port entrypoint not found: %s\n", resolved_path);
            return 127;
        }
        fprintf(stderr, "couchmix-portmaster: refused port entrypoint: %s\n", resolved_path);
        return 2;
    }
    close(entry_fd);

    char *envp[MAX_ENV_ITEMS];
    build_sanitized_env(envp);

    if (has_suffix_ci(resolved_path, ".sh")) {
        const char *sh = find_shell();
        if (!sh) {
            fprintf(stderr, "couchmix-portmaster: /bin/bash is not installed\n");
            return 127;
        }
        char *exec_argv[] = { (char *)sh, resolved_path, NULL };
        execve(sh, exec_argv, envp);
        perror("couchmix-portmaster: execve");
        return 126;
    }

    if (access(resolved_path, X_OK) != 0) {
        fprintf(stderr, "couchmix-portmaster: entrypoint is not executable: %s\n", resolved_path);
        return 126;
    }
    char *exec_argv[] = { resolved_path, NULL };
    execve(resolved_path, exec_argv, envp);
    perror("couchmix-portmaster: execve");
    return 126;
}
